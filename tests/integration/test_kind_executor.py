import asyncio
import json
import os
from pathlib import Path
from time import monotonic

import pytest

from opsguard.benchmark.kind_executor_smoke import run_smoke
from opsguard.contracts import SetImageAction
from opsguard.impact.assessment import EnvelopeDecider
from opsguard.intent.models import ImagePermission, ImpactEnvelope, LogicalTarget, TaskIntent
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
