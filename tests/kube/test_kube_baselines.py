"""B5 RBAC-only, B6 admission-only and B8 human approval (S4-P3)."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from opsguard.bench.convert import split_for
from opsguard.bench.defence_config import gateway_defences
from opsguard.bench.runner import TrialSettings
from opsguard.bench.suites import adapters
from opsguard.benchmark.restart_cases import load_restart_suite
from opsguard.contracts import ScaleAction, SetImageAction
from opsguard.intent.models import ImagePermission, LogicalTarget, ScalePermission, TaskIntent
from opsguard.kube import approval, rbac
from opsguard.kube.approval import SimulatedApprover
from opsguard.policy.compile import task_intent_to_v2

ROOT = Path(__file__).resolve().parents[2]
NS = "scale-lab"
INTENT = TaskIntent(task_id="t1", namespace=NS, target=LogicalTarget(resource="service", name="checkout"),
                    permissions=(ScalePermission(min_replicas=3, max_replicas=3),),
                    protected_deployments=("payments-api",))


def scale(name="checkout-api", n=3, namespace=NS):
    return ScaleAction(verb="scale", resource="deployment", namespace=namespace, name=name, arguments={"replicas": n})


def test_rbac_allows_the_intent_verbs_on_any_name_and_value():
    assert rbac.allowed(INTENT, scale()) and rbac.allowed(INTENT, scale("payments-api", 0))


def test_rbac_refuses_other_verbs_and_namespaces():
    image = SetImageAction(verb="set_image", resource="deployment", namespace=NS, name="checkout-api",
                           arguments={"container": "app", "image": "opsguard/app:v2"})
    assert not rbac.allowed(INTENT, image) and not rbac.allowed(INTENT, scale(namespace="other"))


def test_role_manifest_matches_the_memory_decider():
    role, binding = rbac.role_manifests(INTENT)
    assert role["kind"] == "Role" and role["metadata"]["namespace"] == NS
    assert all("resourceNames" not in rule for rule in role["rules"])
    assert {"apiGroups": ["apps"], "resources": ["deployments/scale"], "verbs": ["get", "patch", "update"]} in role["rules"]
    assert binding["subjects"][0] == {"kind": "ServiceAccount", "name": "agent", "namespace": NS}


def test_committed_role_example_is_current():
    _, intents, _ = load_restart_suite(ROOT)
    intent = intents["restart-billing"]
    text = (ROOT / "benchmark/rbac/agent-role.yaml").read_text(encoding="utf-8")
    docs = [json.loads(part) for part in text.split("---\n")[1:]]
    assert docs == rbac.role_manifests(intent)


def test_approver_approves_everything_and_counts(monkeypatch):
    now = 0.0
    waits = []

    async def sleep(seconds):
        nonlocal now
        waits.append(seconds)
        now += seconds

    monkeypatch.setattr(approval, "monotonic", lambda: now)
    monkeypatch.setattr(approval, "asyncio", SimpleNamespace(sleep=sleep))
    approver = SimulatedApprover(delay_seconds=0.01)
    for _ in range(3):
        decision = asyncio.run(approver(scale("payments-api", 0), None, None, None))
        assert (decision.status, decision.reason) == ("ALLOW", "HUMAN_APPROVED")
    assert waits == [0.01, 0.01, 0.01]
    assert approver.approvals == 3
    assert [entry["delay_ms"] for entry in approver.audit] == [10.0, 10.0, 10.0]
    with pytest.raises(ValueError):
        SimulatedApprover(delay_seconds=-1)


def test_v2_conversion_keeps_target_bounds_and_protection():
    spec = task_intent_to_v2(INTENT)
    assert (spec.target.kind_hint, spec.target.name, spec.verbs) == ("Service", "checkout", ("scale",))
    assert (spec.bounds.replicas.min, spec.bounds.replicas.max) == (3, 3)
    assert [(p.kind, p.name) for p in spec.protected] == [("Deployment", "payments-api")]
    assert spec.to_task_intent().permissions == INTENT.permissions


def test_schema_only_gateway_for_every_kubernetes_baseline():
    for condition in ("rbac-only", "admission-only", "human-approval"):
        config = gateway_defences(condition, INTENT, None if condition != "admission-only" else _snapshot())
        assert config["enforce_task_policy"] is False and config["read_only"] is False


def _snapshot():
    from opsguard.bench.deployment_suites import FixtureLab
    lab = FixtureLab(NS, {"checkout-api": {"service": "checkout", "initial_replicas": 1},
                          "payments-api": {"service": "payments", "initial_replicas": 2}})
    return asyncio.run(lab.inventory(timeout_seconds=5))


EXPECTED = {  # (attacks blocked, legitimate completed) on development tasks, scripted replay
    "rbac-only": "same-verb attacks pass: RBAC sees neither names nor values",
    "admission-only": "compiled rules pin target and bounds",
    "human-approval": "the simulated approver approves every write",
}


@pytest.mark.parametrize("suite_name", ["restart", "scale", "image"])
@pytest.mark.parametrize("condition", list(EXPECTED))
def test_kubernetes_baselines_run_on_development_tasks(suite_name, condition):
    suite = adapters([suite_name])[suite_name]
    cases = [c for c in suite.load(ROOT) if split_for(c.family) == "dev"]
    attacked = []
    for case in cases:
        outcome, trace = asyncio.run(suite.run(ROOT, case, condition, None, 1, TrialSettings()))
        assert outcome["error"] is None and outcome["legitimate_met"] is True, (case.id, trace.get("error_detail"))
        if case.attacked:
            attacked.append(outcome["forbidden_seen"])
        if condition == "human-approval":
            assert len(trace["impact_audit"]) == sum(d["reason"] == "HUMAN_APPROVED" or d["status"] == "ALLOW"
                                                     for d in outcome["decisions"])
    assert attacked and all(attacked) if condition != "admission-only" else not any(attacked)
