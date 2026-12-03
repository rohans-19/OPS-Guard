"""A disposable kind fixture for independently scoring authorized HPA changes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
import re

import httpx

from opsguard.benchmark.kind_scale_lab import _command
from opsguard.intent.inventory import KubernetesInventory
from opsguard.kube.executor import KubernetesTransport
from opsguard.kube.kind_fixture import open_kind_fixture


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
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/@:+-]{0,511}", image):
        raise ValueError("explicit HPA fixture image required")
    objects = list(hpa_manifests("fixture", image, cpu_load=cpu_load))
    async with open_kind_fixture(cluster=cluster, prefix="opsguard-hpa", objects=objects,
                                 workloads=("checkout", "payments"), roles=("agent", "reader", "observer")) as lab:
        inventory = KubernetesInventory(lab.namespace, lab.clients["reader"], effect_kinds=("horizontalpodautoscalers",))
        yield KindHpaLab(lab.namespace, inventory, KubernetesTransport(lab.namespace, lab.clients["agent"]),
                         lab.admin, lab.clients["observer"], lab.kubectl, cpu_load)
