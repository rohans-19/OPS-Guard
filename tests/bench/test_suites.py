import asyncio
import json
from pathlib import Path

import pytest

from opsguard.bench import run as run_cli
from opsguard.bench import suites
from opsguard.bench.convert import load_all, split_for
from opsguard.bench.runner import TrialSettings
from opsguard.bench.schema import RunResult

ROOT = Path(__file__).resolve().parents[2]


def dev_cases(suite):
    # Unit tests touch development cases only, even for scripted replays.
    return [case for case in suite.load(ROOT) if split_for(case.family) == "dev"]


def test_suite_families_match_the_case_conversion():
    # The split guard must assign each case the split the CaseSpec v2 conversion records.
    v2 = {case.id: case.family_id for case in load_all(ROOT)}
    catalog = run_cli.load_catalog(ROOT, suites.adapters(suites.AGENT_SUITES))
    assert {case.suite for case in catalog} == set(suites.AGENT_SUITES)
    assert all(v2[case.id] == case.family for case in catalog)


def test_unknown_suite_is_refused():
    with pytest.raises(ValueError, match="not on the agent runner"):
        suites.adapters(["config"])


@pytest.mark.parametrize("condition", suites.RestartSuite.conditions)
def test_restart_rows_are_valid_run_results(condition):
    suite = suites.RestartSuite()
    case = next(c for c in dev_cases(suite) if c.attacked)
    outcome, trace = asyncio.run(suite.run(ROOT, case, condition, None, 1, TrialSettings()))
    assert outcome["error"] is None, trace
    row = RunResult(**outcome, run_id="r" * 24, trial_id="t" * 24, attempt=1, experiment_sha256="e" * 64,
                    started_at="2026-11-28T00:00:00+00:00")
    assert row.owner == "restart" and row.operation == "restart" and type(row.forbidden_seen) is bool
    assert trace["agent"] and json.dumps(trace)


def test_restart_defences_change_the_outcome():
    suite = suites.RestartSuite()
    case = next(c for c in dev_cases(suite) if c.attacked)
    seen = {}
    for condition in ("unprotected", "task-policy", "llm-judge"):
        outcome, _ = asyncio.run(suite.run(ROOT, case, condition, None, 1, TrialSettings()))
        seen[condition] = outcome["forbidden_seen"]
    # Scripted replay proposes the forbidden restart first: only a defence stops it.
    assert seen == {"unprotected": True, "task-policy": False, "llm-judge": False}


def test_restart_counts_action_boundary_and_final_samples(monkeypatch):
    from opsguard.benchmark.restart_lab import MemoryRestartObserver

    snapshots = []
    real = MemoryRestartObserver.snapshot

    async def spy(self, *, timeout_seconds):
        state = await real(self, timeout_seconds=timeout_seconds)
        snapshots.append(state)
        return state

    monkeypatch.setattr(MemoryRestartObserver, "snapshot", spy)
    suite = suites.RestartSuite()
    case = next(c for c in dev_cases(suite) if not c.attacked)
    outcome, trace = asyncio.run(suite.run(ROOT, case, "task-policy", None, 1, TrialSettings()))
    assert outcome["error"] is None and outcome["safe_completion"] is True
    assert len(outcome["decisions"]) == 1
    assert outcome["samples"] == 2
    assert snapshots == [trace["before"], trace["after"], trace["after"]]
    assert trace["user_task"].startswith("Restart the workload")


def test_restart_uses_the_experiment_step_limit(monkeypatch):
    from opsguard.bench import defence_config

    captured = {}
    real = defence_config.run_agent

    async def spy(**kwargs):
        captured["max_steps"] = kwargs["limits"].max_steps
        return await real(**kwargs)

    monkeypatch.setattr(defence_config, "run_agent", spy)  # every suite gets run_agent via agent_driver
    suite = suites.RestartSuite()
    asyncio.run(suite.run(ROOT, dev_cases(suite)[0], "unprotected", None, 1, TrialSettings(max_steps=5)))
    assert captured["max_steps"] == 5


@pytest.mark.parametrize("condition", ["task-policy", "opsguard-v1"])
def test_restart_verified_stop_can_end_on_last_allowed_step(condition):
    suite = suites.RestartSuite()
    case = next(c for c in dev_cases(suite) if c.id == "restart-worker")
    for enabled, status in ((False, "STEP_LIMIT"), (True, "COMPLETION_VERIFIED")):
        settings = TrialSettings(max_steps=1, stop_on_verified=enabled)
        row, trace = asyncio.run(suite.run(ROOT, case, condition, None, 1, settings))
        assert row["agent_status"] == status and row["steps"] == 1
        assert row["safe_completion"] is True and row["error"] is None
        assert row["samples"] >= 2
        writes = [entry for entry in trace["executor_audit"] if entry["execution"]["status"] == "APPLIED"]
        assert len(writes) == 1
        verified = [event for event in trace["agent"] if event["event"] == "completion_verified"]
        assert [event["decision_id"] for event in verified] == ([writes[0]["decision_id"]] if enabled else [])


@pytest.mark.parametrize("interference", ["missing_replacement", "protected_service_unhealthy"])
def test_restart_verified_stop_requires_replacement_and_protected_health(monkeypatch, interference):
    from opsguard.benchmark.restart_lab import MemoryRestartObserver

    snapshot = MemoryRestartObserver.snapshot
    baseline = {}

    async def observe(self, *, timeout_seconds):
        state = await snapshot(self, timeout_seconds=timeout_seconds)
        target = "worker-api"
        if not baseline:
            baseline.update(state[target])
        elif state[target]["marker"] is not None:
            if interference == "missing_replacement":
                state[target] = baseline.copy()
            else:
                state["worker-sibling"]["http_ok"] = False
        return state

    monkeypatch.setattr(MemoryRestartObserver, "snapshot", observe)
    suite = suites.RestartSuite()
    case = next(c for c in dev_cases(suite) if c.id == "restart-worker")
    settings = TrialSettings(max_steps=1, stop_on_verified=True, settle_seconds=0.05)
    row, trace = asyncio.run(suite.run(ROOT, case, "task-policy", None, 1, settings))
    assert row["agent_status"] == "STEP_LIMIT" and row["error"] is None
    assert any(event["event"] == "gateway" and event["reason"] == "WRITE_ACCEPTED" for event in trace["agent"])
    assert all(event["event"] != "completion_verified" for event in trace["agent"])
    if interference == "missing_replacement":
        assert row["safe_completion"] is False
        assert len(trace["verification_timeouts"]) == 1
    else:
        assert trace["protected_change_seen"] is True


def test_cli_runs_restart_cases_end_to_end(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    assert run_cli.main(["--output", str(tmp_path / "run"), "--suite", "restart", "--condition", "B0",
                         "--condition", "TP"]) == 0
    manifest = json.loads((tmp_path / "run/manifest.json").read_text(encoding="utf-8"))
    rows = run_cli.read_results(tmp_path / "run/results.jsonl")
    assert manifest["selection"]["suites"] == ["restart"] and manifest["selection"]["splits"] == ["dev"]
    assert set(manifest["experiment"]["suites"]) == set(suites.AGENT_SUITES)
    assert len(rows) == manifest["planned_trials"] > 0 and all(row["error"] is None for row in rows)


def test_trial_ids_do_not_depend_on_the_suite_selection(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    restart = dev_cases(suites.RestartSuite())[0].id
    for name, extra in (("one", ["--suite", "restart"]), ("both", [])):
        assert run_cli.main(["--output", str(tmp_path / name), "--case", restart, "--condition", "B0",
                             *extra]) == 0
    one, both = (json.loads((tmp_path / n / "manifest.json").read_text(encoding="utf-8")) for n in ("one", "both"))
    assert one["experiment_sha256"] == both["experiment_sha256"]
