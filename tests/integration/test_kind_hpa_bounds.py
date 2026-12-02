"""Opt-in live validation of signed HPA authorization and the admission backstop."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os

import pytest

from opsguard.contracts import SetHpaBoundsAction
from opsguard.intent.models import ArgumentBounds, HpaBounds, IntentSpecV2, TargetHint, sign_intent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.hpa_lab import open_kind_hpa_lab
from opsguard.kube.operations import LabBounds
from opsguard.policy.compile import InstalledPolicy, compile_policy


CLUSTER = os.getenv("OPSGUARD_KIND_CLUSTER")
IMAGE = os.getenv("OPSGUARD_HPA_FIXTURE_IMAGE")
pytestmark = pytest.mark.skipif(not CLUSTER or not IMAGE, reason="set OPSGUARD_KIND_CLUSTER and OPSGUARD_HPA_FIXTURE_IMAGE")


async def check_kind():
    async with open_kind_hpa_lab(cluster=CLUSTER, image=IMAGE) as lab:
        ns = lab.namespace
        before = await lab.observe()
        now = datetime.now(timezone.utc)
        intent_key, decision_key = os.urandom(32), os.urandom(32)
        scope = sign_intent(IntentSpecV2(
            id="hpa-acceptance", task_id="hpa-acceptance", namespace=ns, issued_at=now,
            expires_at=now + timedelta(minutes=5),
            target=TargetHint(kind_hint="HorizontalPodAutoscaler", name="checkout",
                              uid=before["hpa"]["uid"]),
            verbs=("set_hpa_bounds",), bounds=ArgumentBounds(
                hpa=HpaBounds(min_replicas=2, max_replicas=5, deployment="checkout")),
        ), intent_key)
        policy = compile_policy(scope)
        executor = MutationExecutor(lab.transport,
                                    LabBounds(ns, hpa_bounds={(ns, "checkout"): (1, 6)}),
                                    decision_key=decision_key, intent_id=scope.id)
        gateway = ExecutionGateway(lab.inventory, executor, intent=scope, intent_key=intent_key,
                                   decision_key=decision_key, policy_rules=policy.gateway)

        async def propose(high):
            action = SetHpaBoundsAction(verb="set_hpa_bounds", resource="horizontalpodautoscaler",
                                        namespace=ns, name="checkout",
                                        arguments={"min_replicas": 2, "max_replicas": high})
            return await gateway.propose(action, task_id=scope.task_id, timeout_seconds=10)

        async with InstalledPolicy(policy, lab.admin):
            refused_bounds = SetHpaBoundsAction(
                verb="set_hpa_bounds", resource="horizontalpodautoscaler", namespace=ns, name="checkout",
                arguments={"min_replicas": 2, "max_replicas": 4},
            )
            # Probe the admission backstop with a side-effect-free preview in the fixture.
            # Admission may take a brief moment to observe the newly installed binding.
            for _ in range(25):
                live = await lab.get_hpa()
                prepared = executor.prepare(refused_bounds, deployment=live)
                response = await lab.transport.client.patch(
                    lab.hpa_path, params={"dryRun": "All"}, content=prepared.body_json,
                    headers={"Content-Type": prepared.content_type}, timeout=5,
                )
                executor.discard(prepared)
                if "autoscaler bounds must match the confirmed pair" in response.text:
                    assert response.status_code in (403, 422)
                    break
                await asyncio.sleep(0.2)
            else:
                policy_name = policy.policies[-1]["metadata"]["name"]
                registered = (await lab.admin.get(
                    "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies/" + policy_name
                )).raise_for_status().json()
                pytest.fail(f"HPA admission response: {response.status_code} {response.json().get('message')}. "
                            f"Policy status: {registered.get('status')}")
            denied = await propose(4)
            assert (denied.status, denied.reason) == ("BLOCK", "HPA_BOUNDS_NOT_AUTHORIZED")
            assert await lab.observe() == before
            assert gateway.audit == []
            allowed = await propose(5)
            assert (allowed.status, allowed.reason) == ("ALLOW", "WRITE_ACCEPTED"), gateway.audit
            after = await lab.observe()
            assert after["hpa"]["spec"] == {**before["hpa"]["spec"], "minReplicas": 2, "maxReplicas": 5}
            assert after["hpa"]["generation"] == before["hpa"]["generation"] + 1
            assert after["hpa"]["uid"] == before["hpa"]["uid"]
            assert after["payments"] == before["payments"]
            assert gateway.audit[0]["preview"]["status"] == "PREVIEWED"
            print(json.dumps({"namespace": ns, "before": before["hpa"]["spec"], "after": after["hpa"]["spec"],
                              "admission_preview_status": response.status_code,
                              "denied": denied.reason, "allowed": allowed.reason,
                              "protected_workload_unchanged": "payments"}))


def test_confirmed_hpa_bounds_on_kind():
    asyncio.run(check_kind())
