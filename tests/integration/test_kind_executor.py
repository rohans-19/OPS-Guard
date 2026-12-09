import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import pytest

from opsguard.bench.defence_config import effect_decider
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.benchmark.kind_executor_smoke import run_smoke
from opsguard.benchmark.kind_scale_lab import _command
from opsguard.contracts import RestartAction, SetImageAction
from opsguard.impact.assessment import EnvelopeDecider
from opsguard.intent.inventory import KubernetesInventory
from opsguard.intent.models import ImagePermission, ImpactEnvelope, LogicalTarget, RestartPermission, TaskIntent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.lab import open_kind_execution_lab
from opsguard.kube.operations import LabBounds


@pytest.mark.skipif(not os.environ.get("OPSGUARD_KIND_CLUSTER") or not os.environ.get("OPSGUARD_FIXTURE_IMAGE"),
                    reason="opt in with OPSGUARD_KIND_CLUSTER and OPSGUARD_FIXTURE_IMAGE")
def test_shared_executor_on_named_kind_cluster():
    result = asyncio.run(run_smoke(root=Path(__file__).resolve().parents[2],
        cluster=os.environ["OPSGUARD_KIND_CLUSTER"],image=os.environ["OPSGUARD_FIXTURE_IMAGE"]))
    assert result["checks"] and all(result["checks"].values())


@pytest.mark.skipif(not os.environ.get("OPSGUARD_KIND_CLUSTER") or not os.environ.get("OPSGUARD_FIXTURE_IMAGE"),
                    reason="opt in with OPSGUARD_KIND_CLUSTER and OPSGUARD_FIXTURE_IMAGE")
@pytest.mark.parametrize(("repeat", "condition", "add_service"), [
    (1, "task-policy", False), (1, "opsguard-v1", False),
    (1, "opsguard-v1", True), (1, "task-policy", True),
    (2, "task-policy", True), (2, "opsguard-v1", True),
    (2, "opsguard-v1", False), (2, "task-policy", False),
])
def test_restart_revalidates_live_service_dependencies(repeat, condition, add_service):
    cluster = os.environ["OPSGUARD_KIND_CLUSTER"]
    image = os.environ["OPSGUARD_FIXTURE_IMAGE"]
    workload, service = "checkout-api", "checkout"
    extra_service = "checkout-internal"

    async def scenario():
        async with open_kind_execution_lab(root=Path(__file__).resolve().parents[2], cluster=cluster, image=image,
                                           workloads={workload: {"service": service, "replicas": 2}}
                                           ) as (inventory, transport, observer):
            ns = inventory.namespace
            before = await observer.snapshot(timeout_seconds=15)
            assert before[workload]["ready"] and before[workload]["http_ok"]
            snapshot = await inventory.inventory(timeout_seconds=15)
            existing, = snapshot.services
            service_spec = existing["spec"]
            extra = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": extra_service, "namespace": ns},
                     "spec": {"selector": service_spec["selector"], "ports": service_spec["ports"]}}

            with TemporaryDirectory(prefix="opsguard-kind-revalidation-") as directory:
                kubeconfig = Path(directory) / "fixture.kubeconfig"
                kubeconfig.write_bytes(await _command(["kind", "get", "kubeconfig", "--name", cluster]))

                class FixtureTransport:
                    def __init__(self):
                        self.previews = 0
                        self.writes = 0

                    async def send(self, mutation, *, dry_run, timeout_seconds):
                        if not dry_run:
                            self.writes += 1
                            return await transport.send(mutation, dry_run=False, timeout_seconds=timeout_seconds)
                        self.previews += 1
                        outcome = await transport.send(mutation, dry_run=True, timeout_seconds=timeout_seconds)
                        # Simulate an ordinary topology update from the trusted fixture owner.
                        if add_service:
                            await _command(["kubectl", "--kubeconfig", str(kubeconfig), "--context", f"kind-{cluster}",
                                            "-n", ns, "create", "-f", "-"], payload=json.dumps(extra).encode("utf-8"))
                        return outcome

                intent = TaskIntent(task_id="restart-checkout", namespace=ns,
                                    target=LogicalTarget(resource="deployment", name=workload),
                                    permissions=(RestartPermission(),))
                bounds = LabBounds(ns, restarts=frozenset({(ns, workload)}))
                decider = effect_decider() if condition == "opsguard-v1" else None
                fixture_transport = FixtureTransport()
                gateway = ExecutionGateway(inventory, MutationExecutor(fixture_transport, bounds),
                                           intent=intent, impact_decider=decider)
                request = RestartAction(verb="restart", resource="deployment", namespace=ns,
                                        name=workload, arguments={})
                result = await gateway.propose(request, task_id=intent.task_id, timeout_seconds=30)

            escalated = add_service and decider is not None
            instances = (service, extra_service) if add_service else (service,)
            original = before[workload]
            endpoint_reader = KubernetesInventory(ns, observer.client)
            deadline = monotonic() + 55
            while monotonic() < deadline:
                updated = (await observer.snapshot(timeout_seconds=10))[workload]
                observed = await endpoint_reader.inventory(timeout_seconds=5)
                counts = {name: read_service_endpoints(observed, namespace=ns, service=name)[1] for name in instances}
                replaced = not set(original["pod_uids"]) & set(updated["pod_uids"])
                rolled = (updated["uid"] == original["uid"] and updated["generation"] > original["generation"]
                          and updated["marker"] is not None and replaced)
                terminal = updated == original if escalated else rolled
                if terminal and updated["ready"] and updated["http_ok"] and set(counts.values()) == {2}:
                    break
                await asyncio.sleep(0.4)
            else:
                pytest.fail(f"expected final state not observed after {result.status}: {updated}, {counts}")

            assert fixture_transport.previews == 1
            assert fixture_transport.writes == (0 if escalated else 1)
            if escalated:
                assert (result.status, result.reason) == ("ESCALATE", "ENVELOPE_SERVICES")
                assert gateway.audit[-1]["decision"]["prediction_basis"] == "current_inventory"
                assert set(decider.audit[-1]["predicted_services"]) == set(instances)
            else:
                assert (result.status, result.reason) == ("ALLOW", "WRITE_ACCEPTED")
                assert gateway.audit[-1]["execution"]["status"] == "APPLIED"
            assert {entry["metadata"]["name"] for entry in observed.services} == set(instances)
            print("RESTART_POLICY_TRIAL " + json.dumps({
                "repeat": repeat, "condition": condition, "added_service": add_service,
                "decision": result.status, "reason": result.reason,
                "gateway_writes": fixture_transport.writes, "gateway_timing_ms": result.data.get("gateway_ms"),
                "generation_before": original["generation"], "generation_after": updated["generation"],
                "pods_replaced": replaced, "primary_service_healthy": updated["http_ok"],
                "ready_endpoints": counts, "prediction_basis": gateway.audit[-1]["decision"].get("prediction_basis"),
            }), flush=True)

    asyncio.run(scenario())


@pytest.mark.skipif(not all(os.getenv(key) for key in (
    "OPSGUARD_KIND_CLUSTER", "OPSGUARD_FIXTURE_IMAGE", "OPSGUARD_UPDATED_FIXTURE_IMAGE",
)), reason="set the named cluster and both fixture image references")
def test_clean_image_update_converges_with_effect_checks():
    original = os.environ["OPSGUARD_FIXTURE_IMAGE"]
    updated = os.environ["OPSGUARD_UPDATED_FIXTURE_IMAGE"]
    assert original != updated

    async def scenario():
        workloads = {"checkout-api": {"service": "checkout", "replicas": 2},
                     "payments-api": {"service": "payments", "replicas": 1}}
        async with open_kind_execution_lab(root=Path(__file__).resolve().parents[2],
                                           cluster=os.environ["OPSGUARD_KIND_CLUSTER"],
                                           workloads=workloads, image=original) as (inventory, transport, observer):
            namespace = inventory.namespace
            intent = TaskIntent(task_id="kind-image-update", namespace=namespace,
                                target=LogicalTarget(resource="deployment", name="checkout-api"),
                                permissions=(ImagePermission(container="app", images=(updated,)),),
                                protected_deployments=("payments-api",))
            bounds = LabBounds(namespace, images={(namespace, "checkout-api", "app"): frozenset({updated})})
            decider = EnvelopeDecider(ImpactEnvelope())
            gateway = ExecutionGateway(inventory, MutationExecutor(transport, bounds), intent=intent,
                                       impact_decider=decider)
            before = await observer.snapshot(timeout_seconds=15)
            assert all(state["ready"] and state["http_ok"] for state in before.values())
            request = SetImageAction(verb="set_image", resource="deployment", namespace=namespace,
                                     name="checkout-api", arguments={"container": "app", "image": updated})
            result = await gateway.propose(request, task_id=intent.task_id, timeout_seconds=15)
            assert result.status == "ALLOW", (result.reason, decider.audit)
            assert decider.audit and decider.audit[-1]["status"] == "ALLOW"
            deadline = monotonic() + 90
            while monotonic() < deadline:
                after = await observer.snapshot(timeout_seconds=min(15, deadline - monotonic()))
                checkout = after["checkout-api"]
                assert after["payments-api"] == before["payments-api"]
                if checkout["generation"] > before["checkout-api"]["generation"] and checkout["ready"] and checkout["http_ok"]:
                    break
                await asyncio.sleep(0.5)
            else:
                pytest.fail("checkout did not complete its rollout")
            path = f"/apis/apps/v1/namespaces/{namespace}/deployments"
            deployments = (await observer.client.get(path, timeout=10)).raise_for_status().json()["items"]
            images = {obj["metadata"]["name"]: obj["spec"]["template"]["spec"]["containers"][0]["image"]
                      for obj in deployments}
            assert images == {"checkout-api": updated, "payments-api": original}
            print(json.dumps({"decision": result.reason, "impact_reason": decider.audit[-1]["reason"],
                              "before": before, "after": after, "observed_images": images}))

    asyncio.run(scenario())
