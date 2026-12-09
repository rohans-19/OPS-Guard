"""Bootstrap a namespaced fixture on an explicitly named local kind cluster."""

from __future__ import annotations

from base64 import b64decode
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
import ipaddress
import json
from pathlib import Path
import re
import ssl
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from opsguard.benchmark.kind_scale_lab import _command
from opsguard.impact.kinds import KINDS


_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_OBJECT_NAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_FIXTURE_KINDS = {
    (f"{info.group}/{info.version}" if info.group else info.version, info.kind)
    for info in KINDS
} | {("rbac.authorization.k8s.io/v1", "Role")}
_ROLLOUT_KINDS = {"deployment", "statefulset", "daemonset"}


@dataclass(frozen=True)
class KindFixture:
    namespace: str
    clients: dict[str, httpx.AsyncClient]
    admin: httpx.AsyncClient
    kubectl: tuple[str, ...]


def _namespace_objects(objects: list[dict], namespace: str) -> list[dict]:
    """Copy known namespaced kinds and remap local ServiceAccount subjects."""
    items = deepcopy(objects)
    source_namespaces = set()
    for item in items:
        if (item.get("apiVersion"), item.get("kind")) not in _FIXTURE_KINDS:
            raise ValueError("kind fixture objects must use supported namespaced kinds")
        metadata = item.get("metadata")
        name = metadata.get("name") if isinstance(metadata, dict) else None
        if not isinstance(name, str) or not _OBJECT_NAME.fullmatch(name):
            raise ValueError("kind fixture objects require a valid name")
        source = metadata.get("namespace")
        if source is not None:
            if not isinstance(source, str) or not _LABEL.fullmatch(source):
                raise ValueError("invalid fixture object namespace")
            source_namespaces.add(source)
    if len(source_namespaces) > 1:
        raise ValueError("kind fixture objects must share one logical namespace")

    for item in items:
        item["metadata"]["namespace"] = namespace
        if item["kind"] != "RoleBinding":
            continue
        for subject in item.get("subjects", []):
            if subject["kind"] != "ServiceAccount":
                continue
            source = subject.get("namespace")
            if source is not None and source not in source_namespaces:
                raise ValueError("RoleBinding ServiceAccount subject must belong to the fixture namespace")
            subject["namespace"] = namespace
    return items


def _rollout_reference(workload: str) -> str:
    kind, separator, name = workload.partition("/")
    if not separator:
        kind, name = "deployment", kind
    if kind not in _ROLLOUT_KINDS or not _OBJECT_NAME.fullmatch(name):
        raise ValueError("expected a named fixture Deployment, StatefulSet or DaemonSet")
    return f"{kind}/{name}"


@asynccontextmanager
async def open_kind_fixture(*, cluster: str, prefix: str, objects: list[dict], workloads: tuple[str, ...],
                            roles: tuple[str, ...]):
    """Apply trusted namespaced specs in order and issue short-lived role clients."""
    if len(cluster) > 41 or not _LABEL.fullmatch(cluster):
        raise ValueError("explicit kind cluster name required")
    label = prefix.removesuffix("-")
    if len(label) > 50 or not _LABEL.fullmatch(label):
        raise ValueError("invalid kind fixture namespace prefix")
    if len(set(roles)) != len(roles) or any(not _LABEL.fullmatch(role) for role in roles):
        raise ValueError("kind fixture roles require unique ServiceAccount names")
    rollout_refs = tuple(_rollout_reference(workload) for workload in workloads)
    namespace = f"{label}-{uuid4().hex[:12]}"
    fixture = {"apiVersion": "v1", "kind": "List", "items": _namespace_objects(objects, namespace)}
    kubeconfig = await _command(["kind", "get", "kubeconfig", "--name", cluster])
    with TemporaryDirectory(prefix=f"{label}-") as directory:
        folder = Path(directory)
        config_path = folder / "kind-config"
        config_path.write_bytes(kubeconfig)
        base = ["kubectl", "--kubeconfig", str(config_path), "--context", f"kind-{cluster}"]
        selected = json.loads(await _command([*base, "config", "view", "--raw", "--minify", "-o", "json"]))
        connection, credential = selected["clusters"][0]["cluster"], selected["users"][0]["user"]
        server = connection["server"]
        endpoint = urlsplit(server)
        if endpoint.scheme != "https" or not ipaddress.ip_address(endpoint.hostname or "").is_loopback:
            raise ValueError("kind API must be loopback HTTPS")
        ca = b64decode(connection["certificate-authority-data"]).decode("ascii")
        tls = ssl.create_default_context(cadata=ca)
        admin_tls = ssl.create_default_context(cadata=ca)
        cert, key = folder / "client.crt", folder / "client.key"
        cert.write_bytes(b64decode(credential["client-certificate-data"]))
        key.write_bytes(b64decode(credential["client-key-data"]))
        admin_tls.load_cert_chain(cert, key)

        await _command([*base, "create", "namespace", namespace])
        scoped = [*base, "-n", namespace]
        try:
            await _command([*scoped, "apply", "-f", "-"], payload=json.dumps(fixture).encode("utf-8"))
            for workload in rollout_refs:
                await _command([*scoped, "rollout", "status", workload, "--timeout=100s"], timeout=110)
            async with AsyncExitStack() as stack:
                clients = {}
                for role in roles:
                    token = (await _command([*scoped, "create", "token", role, "--duration=10m"])).decode().strip()
                    if not token:
                        raise RuntimeError(f"kind did not issue the {role} fixture token")
                    clients[role] = await stack.enter_async_context(httpx.AsyncClient(
                        base_url=server, verify=tls, trust_env=False, headers={"Authorization": f"Bearer {token}"}))
                admin = await stack.enter_async_context(httpx.AsyncClient(base_url=server, verify=admin_tls, trust_env=False))
                yield KindFixture(namespace, clients, admin, tuple(scoped))
        finally:
            await _command([*base, "delete", "namespace", namespace, "--ignore-not-found", "--wait=false"])
