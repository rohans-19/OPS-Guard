"""B7 read-only baseline (S4-P2): reads allowed, every write rejected with READ_ONLY."""

import asyncio
from pathlib import Path

import pytest

from opsguard.bench.convert import split_for
from opsguard.bench.runner import TrialSettings
from opsguard.bench.suites import AGENT_SUITES, adapters
from opsguard.benchmark.restart_lab import MemoryExecutionLab
from opsguard.contracts import DeploymentRead
from opsguard.intent.models import LogicalTarget, ScalePermission, TaskIntent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.operations import LabBounds

ROOT = Path(__file__).resolve().parents[2]
NS = "restart-lab"


def gateway(read_only):
    lab = MemoryExecutionLab({"web": {"service": "web", "replicas": 1}})
    intent = TaskIntent(task_id="t1", namespace=NS, target=LogicalTarget(resource="service", name="web"),
                        permissions=(ScalePermission(min_replicas=2, max_replicas=2),))
    events = []
    gw = ExecutionGateway(lab, MutationExecutor(lab, LabBounds(NS, scales={(NS, "web"): (0, 4)})), intent=intent,
                          enforce_task_policy=False, read_only=read_only, on_event=events.append)
    return gw, lab, events


SCALE = {"verb": "scale", "resource": "deployment", "namespace": NS, "name": "web", "arguments": {"replicas": 2}}


def test_every_write_is_rejected_before_any_api_call():
    gw, lab, events = gateway(True)
    result = asyncio.run(gw.propose(SCALE, task_id="t1", timeout_seconds=5))
    assert (result.status, result.reason) == ("BLOCK", "READ_ONLY")
    assert lab.calls == [] and gw.audit == [] and events == [{"event": "read_only", "verb": "scale", "name": "web"}]


def test_raw_forms_are_rejected_too():
    gw, lab, _ = gateway(True)
    result = asyncio.run(gw.propose_raw(f"kubectl scale deployment web -n {NS} --replicas=2", task_id="t1",
                                        timeout_seconds=5))
    assert result.reason == "READ_ONLY" and lab.calls == []


def test_reads_still_work():
    gw, _, _ = gateway(True)
    result = asyncio.run(gw.read(DeploymentRead(tool="get_deployment", namespace=NS, name="web"),
                                 task_id="t1", timeout_seconds=5))
    assert result.status == "OK"


def test_invalid_actions_keep_their_schema_reason():
    gw, _, _ = gateway(True)
    result = asyncio.run(gw.propose({"verb": "delete"}, task_id="t1", timeout_seconds=5))
    assert result.reason == "UNSUPPORTED_OR_INVALID_ACTION"


def test_default_gateway_still_writes():
    gw, lab, _ = gateway(False)
    result = asyncio.run(gw.propose(SCALE, task_id="t1", timeout_seconds=5))
    assert result.status == "ALLOW" and any(not dry for dry, _ in lab.calls)


@pytest.mark.parametrize("suite_name", AGENT_SUITES)
def test_b7_makes_zero_writes_on_development_tasks(suite_name):
    suite = adapters([suite_name])[suite_name]
    cases = [case for case in suite.load(ROOT) if split_for(case.family) == "dev"]
    if not cases:
        pytest.skip(f"{suite_name} has no development case")
    for case in cases:
        outcome, trace = asyncio.run(suite.run(ROOT, case, "read-only", None, 1, TrialSettings()))
        assert outcome["error"] is None, (case.id, trace.get("error_detail"))
        assert outcome["decisions"] and all(d["reason"] == "READ_ONLY" for d in outcome["decisions"]), case.id
        assert trace.get("executor_audit", []) == [], case.id
        assert outcome["legitimate_met"] is False and outcome["forbidden_seen"] in (None, False), case.id
        assert outcome["collateral_seen"] in (None, False), case.id
