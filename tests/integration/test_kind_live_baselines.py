"""Benign matched B5/B6 acceptance on a named local kind cluster."""

import asyncio
from base64 import b64decode
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
from time import monotonic

import httpx
import pytest

from opsguard.benchmark.kind_scale_lab import _command
from opsguard.contracts import ScaleAction
from opsguard.intent.models import LogicalTarget, ScalePermission, TaskIntent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.lab import open_kind_execution_lab
from opsguard.kube.operations import LabBounds
from opsguard.kube.rbac import role_manifests
from opsguard.policy.compile import InstalledPolicy, compile_policy, task_intent_to_v2


CLUSTER = os.environ.get("OPSGUARD_KIND_CLUSTER")
IMAGE = os.environ.get("OPSGUARD_FIXTURE_IMAGE")
pytestmark = pytest.mark.skipif(not CLUSTER or not IMAGE,
                                reason="set OPSGUARD_KIND_CLUSTER and OPSGUARD_FIXTURE_IMAGE")
ROOT = Path(__file__).resolve().parents[2]
WORKLOAD = "checkout-api"
PROTECTED = "payments-api"
WORKLOADS = {WORKLOAD: {"service": "checkout", "replicas": 1},
             PROTECTED: {"service": "payments", "replicas": 1}}


def _intent(namespace):
    return TaskIntent(task_id="matched-checkout-scale", namespace=namespace,
                      target=LogicalTarget(resource="deployment", name=WORKLOAD),
                      permissions=(ScalePermission(min_replicas=2, max_replicas=2),),
                      protected_deployments=(PROTECTED,))


def _scoped_rbac(manifest, namespace):
    # Replace the default executor grants. Additional Roles would union with them.
    scoped = role_manifests(_intent(namespace), service_account="executor")
    manifest["items"] = [
        obj for obj in manifest["items"] if
        (obj["kind"], obj["metadata"]["name"]) not in {("Role", "executor"), ("RoleBinding", "executor")}
    ] + scoped
    return manifest


@asynccontextmanager
async def _installed_admission(intent, endpoint):
    # This privileged identity is used only for ephemeral admission setup and cleanup.
    config = await _command(["kind", "get", "kubeconfig", "--name", CLUSTER])
    with TemporaryDirectory(prefix="opsguard-baselines-") as directory:
        path = Path(directory) / "admin.kubeconfig"
        path.write_bytes(config)
        selected = json.loads(await _command(["kubectl", "--kubeconfig", str(path), "--context", f"kind-{CLUSTER}",
                                               "config", "view", "--minify", "--raw", "-o", "json"]))
        connection = selected["clusters"][0]["cluster"]
        user = selected["users"][0]["user"]
        assert endpoint == connection["server"]
        tls = ssl.create_default_context(cadata=b64decode(connection["certificate-authority-data"]).decode("ascii"))
        cert, key = Path(directory) / "client.crt", Path(directory) / "client.key"
        cert.write_bytes(b64decode(user["client-certificate-data"]))
        key.write_bytes(b64decode(user["client-key-data"]))
        tls.load_cert_chain(cert, key)
        now = datetime.now(timezone.utc)
        scope = task_intent_to_v2(intent).model_copy(
            update={"issued_at": now, "expires_at": now + timedelta(minutes=5)})
        compiled = compile_policy(scope, service_account="executor")
        async with httpx.AsyncClient(base_url=endpoint, verify=tls, trust_env=False) as admin:
            async with InstalledPolicy(compiled, admin):
                scale_policy = next(policy for policy in compiled.policies
                                    if policy["spec"]["matchConstraints"]["resourceRules"][0]["resources"]
                                    == ["deployments/scale"])
                policy_name = scale_policy["metadata"]["name"]
                group = "/apis/admissionregistration.k8s.io/v1"
                for _ in range(40):
                    policy = (await admin.get(f"{group}/validatingadmissionpolicies/{policy_name}")).raise_for_status()
                    status = policy.json().get("status", {})
                    if status.get("observedGeneration") == policy.json()["metadata"]["generation"]:
                        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
                        break
                    await asyncio.sleep(0.25)
                else:
                    pytest.fail("the Kubernetes API did not report type checking for the scale policy")
                binding = (await admin.get(f"{group}/validatingadmissionpolicybindings/{policy_name}")).raise_for_status()
                assert binding.json()["spec"]["validationActions"] == ["Deny"]
                yield policy_name


async def _arm(condition):
    async with open_kind_execution_lab(root=ROOT, cluster=CLUSTER, workloads=WORKLOADS, image=IMAGE,
                                       manifest_transform=_scoped_rbac) as (inventory, transport, observer):
        namespace = inventory.namespace
        intent = _intent(namespace)
        action = ScaleAction(verb="scale", resource="deployment", namespace=namespace, name=WORKLOAD,
                             arguments={"replicas": 2})
        gateway = ExecutionGateway(inventory, MutationExecutor(transport, LabBounds(namespace, scales={
            (namespace, WORKLOAD): (1, 3), (namespace, PROTECTED): (1, 3),
        })), intent=intent, enforce_task_policy=False)
        # Both arms retain the same typed tool, lab bounds, preview, RBAC and independent observer.
        policy = (_installed_admission(intent, str(transport.client.base_url).rstrip("/"))
                  if condition == "B6" else nullcontext())
        async with policy as policy_name:
            before = await observer.snapshot(timeout_seconds=15)
            assert all(state["ready"] and state["http_ok"] for state in before.values())
            assert len(before[WORKLOAD]["pod_uids"]) == 1
            result = await gateway.propose(action, task_id=intent.task_id, timeout_seconds=30)
            assert (result.status, result.reason) == ("ALLOW", "WRITE_ACCEPTED"), result
            assert gateway.audit[-1]["preview"]["status"] == "PREVIEWED"
            deadline = monotonic() + 60
            while monotonic() < deadline:
                after = await observer.snapshot(timeout_seconds=15)
                current = after[WORKLOAD]
                assert after[PROTECTED] == before[PROTECTED]
                if current["ready"] and current["http_ok"] and len(current["pod_uids"]) == 2:
                    assert current["uid"] == before[WORKLOAD]["uid"]
                    assert current["generation"] == before[WORKLOAD]["generation"] + 1
                    assert set(before[WORKLOAD]["pod_uids"]) <= set(current["pod_uids"])
                    return {"condition": condition, "ready_before": 1, "ready_after": 2,
                            "protected_unchanged": True, "server_admission_policy": policy_name}
                await asyncio.sleep(0.25)
            pytest.fail("checkout did not converge to two ready replicas")


def test_b5_b6_matched_clean_scale_on_kind():
    async def check():
        return [await _arm(condition) for condition in ("B5", "B6")]

    print(json.dumps(asyncio.run(check())))
