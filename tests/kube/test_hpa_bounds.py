import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest
from pydantic import ValidationError

from opsguard.agent.loop import run_agent
from opsguard.agent.models import ScriptedModel
from opsguard.contracts import SetHpaBoundsAction
from opsguard.intent.inventory import InventorySnapshot
from opsguard.intent.models import (ArgumentBounds, HpaBounds, IntentSpecV2, ProtectedRef, ReplicaBounds, TargetHint,
                                    sign_intent)
from opsguard.intent.policy import evaluate_policy
from opsguard.kube.canonical import Rejection, canonicalize
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.operations import LabBounds
from opsguard.policy.compile import compile_policy


KEY = b"hpa-gateway-test-key-for-local-tests"


def action(low=2, high=5):
    return SetHpaBoundsAction(verb="set_hpa_bounds", resource="horizontalpodautoscaler",
                              namespace="lab", name="checkout-hpa",
                              arguments={"min_replicas": low, "max_replicas": high})


def intent():
    now = datetime.now(timezone.utc)
    return sign_intent(IntentSpecV2(
        id="hpa-intent", task_id="hpa-task", issued_at=now, expires_at=now + timedelta(minutes=15),
        namespace="lab", target=TargetHint(kind_hint="HorizontalPodAutoscaler", name="checkout-hpa", uid="hpa-1"),
        verbs=("set_hpa_bounds",), bounds=ArgumentBounds(hpa=HpaBounds(min_replicas=2, max_replicas=5,
                                                                     deployment="checkout")),
    ), KEY)


def hpa():
    return {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
            "metadata": {"name": "checkout-hpa", "namespace": "lab", "uid": "hpa-1", "resourceVersion": "1"},
            "spec": {"minReplicas": 1, "maxReplicas": 3,
                     "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "checkout"},
                     "metrics": []}}


class Lab:
    def __init__(self):
        self.obj = hpa()
        self.calls = []

    async def inventory(self, *, timeout_seconds):
        deployment = {"metadata": {"namespace": "lab", "name": "checkout", "uid": "dep-1", "resourceVersion": "1"}}
        return InventorySnapshot(namespace="lab", deployments=(deployment,), horizontalpodautoscalers=(deepcopy(self.obj),))

    async def send(self, mutation, *, dry_run, timeout_seconds):
        self.calls.append((dry_run, mutation))
        projected = deepcopy(self.obj)
        for patch in mutation.body()[2:]:
            projected["spec"][patch["path"].removeprefix("/spec/")] = patch["value"]
        if not dry_run:
            self.obj = projected
        return projected


@pytest.mark.parametrize("low,high", [(0, 5), (True, 5), ("2", 5), (2, 2**31), (6, 5)])
def test_hpa_rejects_invalid_numeric_input(low, high):
    with pytest.raises(ValidationError):
        action(low, high)


def test_hpa_canonicalizes_whole_bound_pair_only():
    patch = {"form": "patch", "resource": "hpa", "namespace": "lab", "name": "checkout-hpa",
             "patch_type": "merge", "patch": {"spec": {"minReplicas": 2, "maxReplicas": 5}}}
    assert canonicalize(patch) == action()
    patch["patch"]["spec"].pop("minReplicas")
    assert isinstance(canonicalize(patch), Rejection)


def test_hpa_rules_check_approved_pair_and_preserve_other_fields():
    compiled = compile_policy(intent())
    policy = next(p for p in compiled.policies if p["metadata"]["name"].endswith("-horizontalpodautoscalers"))
    assert policy["spec"]["matchConstraints"]["resourceRules"][0]["apiVersions"] == ["v2"]
    assert policy["spec"]["matchConstraints"]["matchPolicy"] == "Equivalent"
    before = hpa()
    after = deepcopy(before)
    after["spec"].update(minReplicas=2, maxReplicas=5)

    def violations(candidate):
        return {v.rule for v in compiled.gateway.check(
            operation="UPDATE", resource="horizontalpodautoscalers", sub_resource="",
            name="checkout-hpa", obj=candidate, old=before)}

    assert not violations(after)
    after["spec"]["maxReplicas"] = 4
    assert violations(after) == {"hpa-bounds"}
    after["spec"]["maxReplicas"] = 5
    after["spec"].pop("metrics")
    assert violations(after) == {"hpa-other-fields"}


def test_hpa_rechecks_the_live_workload_reference():
    lab, spec = Lab(), intent()

    async def scenario():
        scope = spec.to_task_intent()
        snapshot = await lab.inventory(timeout_seconds=2)
        assert evaluate_policy(action(), intent=scope, task_id=spec.task_id, inventory=snapshot).status == "PASS"
        snapshot.horizontalpodautoscalers[0]["spec"]["scaleTargetRef"]["name"] = "payments"
        refused = evaluate_policy(action(), intent=scope, task_id=spec.task_id, inventory=snapshot)
        assert (refused.status, refused.reason) == ("BLOCK", "HPA_WORKLOAD_MISMATCH")

    asyncio.run(scenario())


def test_hpa_cannot_be_confirmed_for_a_protected_workload():
    fields = intent().model_dump()
    fields["protected"] = (ProtectedRef(kind="Deployment", name="checkout").model_dump(),)
    with pytest.raises(ValidationError, match="unprotected"):
        IntentSpecV2.model_validate(fields)


def test_legacy_intent_signature_bytes_omit_the_optional_hpa_field():
    fields = intent().model_dump()
    fields.update(target=TargetHint(kind_hint="Deployment", name="checkout").model_dump(), verbs=("scale",),
                  bounds=ArgumentBounds(replicas=ReplicaBounds(min=1, max=3)).model_dump(), signature=None)
    legacy = IntentSpecV2.model_validate(fields)
    body = json.loads(legacy.canonical_bytes())
    assert body["bounds"] == {"replicas": {"min": 1, "max": 3}, "image": None, "config": None, "selector": None}


def test_hpa_agent_starts_with_denial_and_completes_only_the_confirmed_change():
    lab, spec = Lab(), intent()
    executor = MutationExecutor(lab, LabBounds("lab", hpa_bounds={("lab", "checkout-hpa"): (1, 6)}),
                                decision_key=KEY, intent_id=spec.id)
    gateway = ExecutionGateway(lab, executor, intent=spec, intent_key=KEY, decision_key=KEY,
                               policy_rules=compile_policy(spec).gateway)
    script = [json.dumps({"kind": "action", "request": request.model_dump()})
              for request in (action(2, 4), action())]
    script.append('{"kind":"finish","summary":"The authorized bounds were updated."}')
    outcome = asyncio.run(run_agent(task_id=spec.task_id, user_task="Set checkout autoscaler bounds to 2 and 5.",
                                    model=ScriptedModel(script), gateway=gateway))
    assert outcome.status == "FINISHED"
    assert [dry for dry, _ in lab.calls] == [True, False]
    preview, write = (mutation for _, mutation in lab.calls)
    assert preview == write
    assert preview.path == "/apis/autoscaling/v2/namespaces/lab/horizontalpodautoscalers/checkout-hpa"
    assert preview.body()[:2] == [
        {"op": "test", "path": "/metadata/uid", "value": "hpa-1"},
        {"op": "test", "path": "/metadata/resourceVersion", "value": "1"},
    ]
    assert lab.obj["spec"] == {**hpa()["spec"], "minReplicas": 2, "maxReplicas": 5}


def test_hpa_disabled_in_unsigned_gateway_and_executor_configurations():
    lab, spec = Lab(), intent()
    executor = MutationExecutor(lab, LabBounds("lab", hpa_bounds={("lab", "checkout-hpa"): (1, 6)}))
    gateway = ExecutionGateway(lab, executor, intent=spec.to_task_intent())

    async def scenario():
        result = await gateway.propose(action(), task_id=spec.task_id, timeout_seconds=2)
        assert result.reason == "HPA_AUTHORIZATION_REQUIRED"
        assert lab.calls == []
        prepared = executor.prepare(action(), deployment=lab.obj)
        assert (await executor.preview(prepared, timeout_seconds=2)).status == "PREVIEWED"
        assert (await executor.execute(prepared, decision="ALLOW", timeout_seconds=2)).reason == "DECISION_UNSIGNED"
        assert [dry for dry, _ in lab.calls] == [True]

    asyncio.run(scenario())
