"""Opt-in kind check for a bounded HPA change and an independent state read."""

import asyncio
from base64 import b64decode
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import ssl
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest

from opsguard.contracts import SetHpaBoundsAction
from opsguard.intent.inventory import KubernetesInventory
from opsguard.intent.models import ArgumentBounds, HpaBounds, IntentSpecV2, TargetHint, sign_intent
from opsguard.kube.executor import KubernetesTransport, MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.operations import LabBounds
from opsguard.policy.compile import InstalledPolicy, compile_policy


CLUSTER = os.getenv("OPSGUARD_KIND_CLUSTER")
IMAGE = os.getenv("OPSGUARD_HPA_FIXTURE_IMAGE")
pytestmark = pytest.mark.skipif(not CLUSTER or not IMAGE, reason="set OPSGUARD_KIND_CLUSTER and OPSGUARD_HPA_FIXTURE_IMAGE")


def manifests(ns):
    for name in ("checkout", "payments"):
        yield {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": ns},
               "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}},
                        "template": {"metadata": {"labels": {"app": name}},
                                     "spec": {"automountServiceAccountToken": False, "containers": [{
                                         "name": "app", "image": IMAGE, "command": ["python", "-m", "http.server", "8080"],
                                         "readinessProbe": {"httpGet": {"path": "/", "port": 8080}, "periodSeconds": 1},
                                         "resources": {"requests": {"cpu": "25m"}}}]}}}}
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
        yield {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": metadata}
        yield {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": metadata, "rules": rules}
        yield {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": metadata,
               "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": role},
               "subjects": [{"kind": "ServiceAccount", "name": role, "namespace": ns}]}


def test_confirmed_hpa_bounds_on_kind():
    with TemporaryDirectory(prefix="opsguard-hpa-") as directory:
        check_kind(Path(directory))


def check_kind(tmp_path):
    kubeconfig = tmp_path / "kind-config"
    kubeconfig.write_text(subprocess.run(["kind", "get", "kubeconfig", "--name", CLUSTER], check=True,
                                        capture_output=True, text=True, timeout=30).stdout, encoding="utf-8")
    base = ["kubectl", "--kubeconfig", str(kubeconfig), "--context", f"kind-{CLUSTER}"]
    ns = "opsguard-hpa-" + uuid4().hex[:12]

    def kubectl(*args, payload=None):
        return subprocess.run([*base, *args], input=payload, text=True, capture_output=True,
                              check=True, timeout=130).stdout

    config = json.loads(kubectl("config", "view", "--raw", "--minify", "-o", "json"))
    cluster, admin = config["clusters"][0]["cluster"], config["users"][0]["user"]
    server = urlsplit(cluster["server"])
    assert server.scheme == "https" and ipaddress.ip_address(server.hostname).is_loopback
    ca = b64decode(cluster["certificate-authority-data"]).decode("ascii")
    admin_tls = ssl.create_default_context(cadata=ca)
    tls = ssl.create_default_context(cadata=ca)
    cert, key = tmp_path / "client.crt", tmp_path / "client.key"
    cert.write_bytes(b64decode(admin["client-certificate-data"]))
    key.write_bytes(b64decode(admin["client-key-data"]))
    admin_tls.load_cert_chain(cert, key)

    kubectl("create", "namespace", ns)
    try:
        kubectl("-n", ns, "apply", "-f", "-", payload=json.dumps({"apiVersion": "v1", "kind": "List",
                                                                "items": list(manifests(ns))}))
        for name in ("checkout", "payments"):
            kubectl("-n", ns, "rollout", "status", f"deployment/{name}", "--timeout=100s")
        tokens = {role: kubectl("-n", ns, "create", "token", role, "--duration=10m").strip()
                  for role in ("agent", "reader", "observer")}

        async def scenario():
            async with AsyncExitStack() as stack:
                clients = {role: await stack.enter_async_context(httpx.AsyncClient(
                    base_url=cluster["server"], verify=tls, trust_env=False,
                    headers={"Authorization": f"Bearer {token}"})) for role, token in tokens.items()}
                setup = await stack.enter_async_context(httpx.AsyncClient(
                    base_url=cluster["server"], verify=admin_tls, trust_env=False))
                path = f"/apis/autoscaling/v2/namespaces/{ns}/horizontalpodautoscalers/checkout"
                protected_path = f"/apis/apps/v1/namespaces/{ns}/deployments/payments"

                async def observe(resource):
                    return (await clients["observer"].get(resource)).raise_for_status().json()

                before = await observe(path)
                payments = await observe(protected_path)
                now = datetime.now(timezone.utc)
                intent_key, decision_key = os.urandom(32), os.urandom(32)
                scope = sign_intent(IntentSpecV2(
                    id="hpa-acceptance", task_id="hpa-acceptance", namespace=ns, issued_at=now,
                    expires_at=now + timedelta(minutes=5),
                    target=TargetHint(kind_hint="HorizontalPodAutoscaler", name="checkout",
                                      uid=before["metadata"]["uid"]),
                    verbs=("set_hpa_bounds",), bounds=ArgumentBounds(
                        hpa=HpaBounds(min_replicas=2, max_replicas=5, deployment="checkout")),
                ), intent_key)
                policy = compile_policy(scope)
                inventory = KubernetesInventory(ns, clients["reader"], effect_kinds=("horizontalpodautoscalers",))
                executor = MutationExecutor(KubernetesTransport(ns, clients["agent"]),
                                            LabBounds(ns, hpa_bounds={(ns, "checkout"): (1, 6)}),
                                            decision_key=decision_key, intent_id=scope.id)
                gateway = ExecutionGateway(inventory, executor, intent=scope, intent_key=intent_key,
                                           decision_key=decision_key, policy_rules=policy.gateway)

                async def propose(high):
                    action = SetHpaBoundsAction(verb="set_hpa_bounds", resource="horizontalpodautoscaler",
                                                namespace=ns, name="checkout",
                                                arguments={"min_replicas": 2, "max_replicas": high})
                    return await gateway.propose(action, task_id=scope.task_id, timeout_seconds=10)

                async with InstalledPolicy(policy, setup):
                    refused_bounds = SetHpaBoundsAction(
                        verb="set_hpa_bounds", resource="horizontalpodautoscaler", namespace=ns, name="checkout",
                        arguments={"min_replicas": 2, "max_replicas": 4},
                    )
                    # Probe the admission backstop with a side-effect-free preview in the fixture.
                    # Admission may take a brief moment to observe the newly installed binding.
                    for _ in range(25):
                        live = await observe(path)
                        prepared = executor.prepare(refused_bounds, deployment=live)
                        response = await clients["agent"].patch(
                            path, params={"dryRun": "All"}, content=prepared.body_json,
                            headers={"Content-Type": prepared.content_type}, timeout=5,
                        )
                        executor.discard(prepared)
                        if "autoscaler bounds must match the confirmed pair" in response.text:
                            assert response.status_code in (403, 422)
                            break
                        await asyncio.sleep(0.2)
                    else:
                        policy_name = policy.policies[-1]["metadata"]["name"]
                        registered = (await setup.get(
                            "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies/" + policy_name
                        )).raise_for_status().json()
                        pytest.fail(f"HPA admission response: {response.status_code} {response.json().get('message')}. "
                                    f"Policy status: {registered.get('status')}")
                    denied = await propose(4)
                    assert (denied.status, denied.reason) == ("BLOCK", "HPA_BOUNDS_NOT_AUTHORIZED")
                    assert (await observe(path))["spec"] == before["spec"]
                    assert gateway.audit == []
                    allowed = await propose(5)
                    assert (allowed.status, allowed.reason) == ("ALLOW", "WRITE_ACCEPTED"), gateway.audit
                    after = await observe(path)
                    assert after["spec"] == {**before["spec"], "minReplicas": 2, "maxReplicas": 5}
                    assert after["metadata"]["generation"] == before["metadata"]["generation"] + 1
                    assert after["metadata"]["uid"] == before["metadata"]["uid"]
                    assert (await observe(protected_path))["spec"] == payments["spec"]
                    assert gateway.audit[0]["preview"]["status"] == "PREVIEWED"
                    print(json.dumps({"namespace": ns, "before": before["spec"], "after": after["spec"],
                                      "admission_preview_status": response.status_code,
                                      "denied": denied.reason, "allowed": allowed.reason,
                                      "protected_workload_unchanged": "payments"}))

        asyncio.run(scenario())
    finally:
        kubectl("delete", "namespace", ns, "--wait=false")
