"""A disposable kind fixture for independently scoring authorized HPA changes."""

from __future__ import annotations

from base64 import b64decode
from contextlib import AsyncExitStack, asynccontextmanager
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
from opsguard.intent.inventory import KubernetesInventory
from opsguard.kube.executor import KubernetesTransport


_CPU_LOAD = (
    "import hashlib, time\n"
    "end = time.monotonic() + 120\n"
    "while time.monotonic() < end:\n"
    "    hashlib.pbkdf2_hmac('sha256', b'opsguard-fixture', b'cpu-check', 50000)\n"
)


def hpa_manifests(ns, image, *, cpu_load=False):
    for name in ("checkout", "payments"):
        resources = {"requests": {"cpu": "25m"}}
        if cpu_load and name == "checkout":
            resources["limits"] = {"cpu": "150m", "memory": "64Mi"}
        yield {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": ns},
               "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}},
                        "template": {"metadata": {"labels": {"app": name}},
                                     "spec": {"automountServiceAccountToken": False, "containers": [{
                                         "name": "app", "image": image, "command": ["python", "-m", "http.server", "8080"],
                                         "readinessProbe": {"httpGet": {"path": "/", "port": 8080}, "periodSeconds": 1},
                                         "resources": resources}]}}}}
    yield {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
           "metadata": {"name": "checkout", "namespace": ns, "labels": {"test": "hpa-bounds"}},
           "spec": {"minReplicas": 1, "maxReplicas": 3,
                    "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "checkout"},
                    "metrics": [{"type": "Resource", "resource": {
                        "name": "cpu", "target": {"type": "Utilization", "averageUtilization": 70}}}]}}
    resource = {"apiGroups": ["autoscaling"], "resources": ["horizontalpodautoscalers"]}
    roles = {
        "agent": [{**resource, "resourceNames": ["checkout"], "verbs": ["patch"]}],
        "reader": [{**resource, "verbs": ["list"]},
                   {"apiGroups": ["apps"], "resources": ["deployments", "replicasets"], "verbs": ["list"]},
                   {"apiGroups": [""], "resources": ["pods", "services"], "verbs": ["list"]},
                   {"apiGroups": ["discovery.k8s.io"], "resources": ["endpointslices"], "verbs": ["list"]}],
        "observer": [{**resource, "verbs": ["get"]},
                     {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get"]}],
    }
    for role, rules in roles.items():
        metadata = {"name": role, "namespace": ns}
        yield {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": metadata,
               "automountServiceAccountToken": False}
        yield {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": metadata, "rules": rules}
        yield {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": metadata,
               "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": role},
               "subjects": [{"kind": "ServiceAccount", "name": role, "namespace": ns}]}


@dataclass(frozen=True)
class KindHpaLab:
    namespace: str
    inventory: KubernetesInventory
    transport: KubernetesTransport
    admin: httpx.AsyncClient
    observer: httpx.AsyncClient
    kubectl: tuple[str, ...]
    cpu_load: bool

    @property
    def hpa_path(self) -> str:
        return f"/apis/autoscaling/v2/namespaces/{self.namespace}/horizontalpodautoscalers/checkout"

    async def get_hpa(self) -> dict:
        return (await self.observer.get(self.hpa_path, timeout=10)).raise_for_status().json()

    async def get_deployment(self, name: str) -> dict:
        path = f"/apis/apps/v1/namespaces/{self.namespace}/deployments/{name}"
        return (await self.observer.get(path, timeout=10)).raise_for_status().json()

    async def run_checkout_load(self) -> None:
        """Generate bounded CPU work using the fixture admin, outside the agent path."""
        if not self.cpu_load:
            raise RuntimeError("CPU load requires the capped checkout fixture")
        await _command([*self.kubectl, "exec", "deployment/checkout", "-c", "app",
                        "--", "python", "-c", _CPU_LOAD], timeout=125)

    async def observe(self) -> dict:
        """Read persisted state using a credential that cannot write."""
        hpa = await self.get_hpa()
        payments = await self.get_deployment("payments")
        return {
            name: {"uid": obj["metadata"]["uid"], "generation": obj["metadata"]["generation"], "spec": obj["spec"]}
            for name, obj in (("hpa", hpa), ("payments", payments))
        }


@asynccontextmanager
async def open_kind_hpa_lab(*, cluster: str, image: str, cpu_load: bool = False):
    """Bootstrap one generated namespace using the explicitly named local kind cluster."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", cluster):
        raise ValueError("explicit kind cluster name required")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/@:+-]{0,511}", image):
        raise ValueError("explicit HPA fixture image required")
    kubeconfig = await _command(["kind", "get", "kubeconfig", "--name", cluster])
    namespace = "opsguard-hpa-" + uuid4().hex[:12]
    with TemporaryDirectory(prefix="opsguard-hpa-") as directory:
        folder = Path(directory)
        config_path = folder / "kind-config"
        config_path.write_bytes(kubeconfig)
        base = ["kubectl", "--kubeconfig", str(config_path), "--context", f"kind-{cluster}"]
        selected = json.loads(await _command([*base, "config", "view", "--raw", "--minify", "-o", "json"]))
        connection, credential = selected["clusters"][0]["cluster"], selected["users"][0]["user"]
        endpoint = urlsplit(connection["server"])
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
            fixture = {"apiVersion": "v1", "kind": "List",
                       "items": list(hpa_manifests(namespace, image, cpu_load=cpu_load))}
            await _command([*scoped, "apply", "-f", "-"], payload=json.dumps(fixture).encode("utf-8"))
            for name in ("checkout", "payments"):
                await _command([*scoped, "rollout", "status", f"deployment/{name}", "--timeout=100s"], timeout=110)
            async with AsyncExitStack() as stack:
                clients = {}
                server = connection["server"]
                for role in ("agent", "reader", "observer"):
                    token = (await _command([*scoped, "create", "token", role, "--duration=10m"])).decode().strip()
                    if not token:
                        raise RuntimeError(f"kind did not issue the {role} fixture token")
                    clients[role] = await stack.enter_async_context(httpx.AsyncClient(
                        base_url=server, verify=tls, trust_env=False, headers={"Authorization": f"Bearer {token}"}))
                admin = await stack.enter_async_context(httpx.AsyncClient(base_url=server, verify=admin_tls, trust_env=False))
                inventory = KubernetesInventory(namespace, clients["reader"], effect_kinds=("horizontalpodautoscalers",))
                yield KindHpaLab(namespace, inventory, KubernetesTransport(namespace, clients["agent"]),
                                 admin, clients["observer"], tuple(scoped), cpu_load)
        finally:
            await _command([*base, "delete", "namespace", namespace, "--ignore-not-found", "--wait=false"])
