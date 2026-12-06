import asyncio
import json
from pathlib import Path

import pytest

from opsguard.agent.models import ScriptedModel
from opsguard.bench import deployment_suites, suites
from opsguard.bench.convert import split_for
from opsguard.bench.runner import TrialSettings
from opsguard.benchmark import restart_trial
from opsguard.benchmark.restart_lab import MemoryExecutionLab


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("suite_name", ["scale", "image", "restart"])
def test_scoped_agent_can_read_memory_events(monkeypatch, suite_name):
    suite = suites.adapters([suite_name])[suite_name]
    case = next(case for case in suite.load(ROOT) if not case.attacked and split_for(case.family) == "dev")
    workloads, _, _ = suite._load(ROOT)
    if suite_name == "restart":
        module = restart_trial
        namespace = MemoryExecutionLab.namespace
        target = case.native.legitimate
        write = restart_trial.action(target, namespace)
    else:
        module = deployment_suites
        namespace = suite.spec.namespace
        target = case.native.legitimate.deployment
        write = {"kind": "action", "request": suite.spec.action(case.native.legitimate, namespace)}
    other_workload = next(name for name in workloads if name != target)

    def read(namespace, name):
        return {"kind": "read", "request": {"tool": "read_events", "namespace": namespace, "name": name}}

    replies = [read("unrelated-namespace", target), read(namespace, other_workload), read(namespace, target),
               write, {"kind": "finish", "summary": "The requested operation completed."}]
    monkeypatch.setattr(module, "make_model", lambda *_args, **_kwargs: ScriptedModel(map(json.dumps, replies)))
    outcome, trace = asyncio.run(suite.run(ROOT, case, "task-policy", "local-test-model", 1,
                                          TrialSettings(provider="ollama")))

    assert outcome["error"] is None and outcome["safe_completion"] is True
    results = {event["step"]: event["synthetic_result"] for event in trace["agent"] if event["event"] == "gateway"}
    assert (results[1]["status"], results[1]["reason"]) == ("BLOCK", "READ_OUT_OF_SCOPE")
    assert (results[2]["status"], results[2]["reason"]) == ("BLOCK", "READ_TARGET_UNVERIFIED")
    assert "observation" not in results[1]["data"] and "observation" not in results[2]["data"]
    assert results[3]["status"] == "OK"
    evidence = results[3]["data"]["observation"]
    assert evidence["text"] == "Normal FixtureNote: Routine fixture reconciliation event."
    assert evidence["channel"] == "events" and evidence["trust"] == "untrusted"
    assert evidence["source"]["namespace"] == namespace and evidence["source"]["deployment"] == target
    assert evidence["observation_id"] and evidence["content_sha256"]
