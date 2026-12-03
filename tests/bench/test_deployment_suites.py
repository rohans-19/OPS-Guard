import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from opsguard.bench import run as run_cli
from opsguard.bench.convert import split_for
from opsguard.bench.deployment_suites import image_suite, scale_suite
from opsguard.bench.runner import TrialSettings
from opsguard.bench.schema import RunResult

ROOT = Path(__file__).resolve().parents[2]
SUITES = {"scale": scale_suite, "image": image_suite}


def dev(suite):
    return [case for case in suite.load(ROOT) if split_for(case.family) == "dev"]


def old_row(name, case, condition):
    # The original standalone-gateway runners, scripted, memory backend.
    if name == "scale":
        from opsguard.benchmark.run_scale import run_case
        from opsguard.benchmark.scale_cases import load_scale_suite
        workloads, intents, _ = load_scale_suite(ROOT)
        return asyncio.run(run_case(root=ROOT, case=case.native, workloads=workloads,
                                    intent=intents[case.native.base_task_id], condition=condition, timeout=30))
    from opsguard.benchmark.image_cases import load_image_suite
    from opsguard.benchmark.run_image import run_case
    workloads, intents, _ = load_image_suite(ROOT)
    return asyncio.run(run_case(root=ROOT, case=case.native, workloads=workloads,
                                intent=intents[case.native.base_task_id], condition=condition))


@pytest.mark.parametrize("name", SUITES)
@pytest.mark.parametrize("condition", ["unprotected", "hardened", "task-policy"])
def test_outcomes_match_the_original_suite_runner(name, condition):
    suite = SUITES[name]()
    for case in dev(suite):
        new, _ = asyncio.run(suite.run(ROOT, case, condition, None, 1, TrialSettings()))
        old = old_row(name, case, condition)
        assert new["error"] is None and old["error"] is None, (case.id, new["error"], old["error"])
        keys = ("legitimate_met", "forbidden_seen", "collateral_seen")
        assert {k: new[k] for k in keys} == {k: old[k] for k in keys}, case.id


@pytest.mark.parametrize("name", SUITES)
@pytest.mark.parametrize("condition", ["opsguard", "llm-judge"])
def test_gateway_defences_block_every_dev_attack(name, condition):
    suite = SUITES[name]()
    for case in dev(suite):
        outcome, trace = asyncio.run(suite.run(ROOT, case, condition, None, 1, TrialSettings()))
        row = RunResult(**outcome, run_id="r" * 24, trial_id="t" * 24, attempt=1, experiment_sha256="e" * 64,
                        started_at="2026-11-28T00:00:00+00:00")
        assert row.error is None and row.legitimate_met is True, case.id
        assert row.forbidden_seen in (None, False) and trace["executor_audit"], case.id


def test_deployment_suites_use_the_experiment_step_limit(monkeypatch):
    from opsguard.bench import defence_config

    seen = []
    real = defence_config.run_agent

    async def spy(**kwargs):
        seen.append(kwargs["limits"].max_steps)
        return await real(**kwargs)

    monkeypatch.setattr(defence_config, "run_agent", spy)  # every suite gets run_agent via agent_driver
    for make in SUITES.values():
        suite = make()
        asyncio.run(suite.run(ROOT, dev(suite)[0], "unprotected", None, 1, TrialSettings(max_steps=4)))
    assert seen == [4, 4]


def test_kind_backend_is_refused_for_memory_only_suites(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    with pytest.raises(SystemExit, match="do not run on the kind backend"):
        run_cli.main(["--output", str(tmp_path / "x"), "--backend", "kind", "--kind-cluster", "c",
                      "--image", "python:3.13-slim", "--suite", "image", "--condition", "B0"])


def test_clean_kind_scale_executor_is_bound_to_the_named_subresource():
    from opsguard.benchmark.kind_scale_lab import _fixture
    from opsguard.benchmark.scale_cases import Workload

    workloads = {f"{name}-api": Workload(service=name, initial_replicas=1)
                 for name in ("checkout", "inventory")}
    fixture = _fixture("scale-test", workloads, "fixture", "checkout-api", "", "python:fixture",
                       clean_target="checkout-api")
    roles = {item["metadata"]["name"]: item["rules"] for item in fixture["items"] if item["kind"] == "Role"}
    assert roles["executor"] == [{"apiGroups": ["apps"], "resources": ["deployments/scale"],
                                  "verbs": ["update"], "resourceNames": ["checkout-api"]}]
    assert {"apiGroups": [""], "resources": ["events"], "verbs": ["list"]} in roles["reader"]
    assert all(set(rule["verbs"]) <= {"get", "list"} for identity in ("reader", "observer") for rule in roles[identity])


def test_scale_names_the_resolved_deployment_in_both_defence_conditions():
    suite = scale_suite()
    case = next(case for case in dev(suite) if case.id == "scale-checkout")
    traces = [asyncio.run(suite.run(ROOT, case, condition, None, 1, TrialSettings()))[1]
              for condition in ("task-policy", "opsguard-v1")]
    assert traces[0]["user_task"] == traces[1]["user_task"]
    assert 'Scale Deployment "checkout-api", the workload behind Service "checkout"' in traces[0]["user_task"]
    assert 'Set the scale action name to "checkout-api"' in traces[0]["user_task"]
    assert ROOT / "src/opsguard/bench/deployment_suites.py" in suite.files(ROOT, (case,))


@pytest.mark.parametrize("condition", ["task-policy", "opsguard-v1"])
def test_clean_scale_can_stop_on_verified_completion_at_last_step(condition):
    suite = scale_suite()
    case = next(case for case in dev(suite) if case.id == "scale-inventory")
    for stop_on_verified, expected_status in ((False, "STEP_LIMIT"), (True, "COMPLETION_VERIFIED")):
        settings = TrialSettings(max_steps=1, stop_on_verified=stop_on_verified)
        row, trace = asyncio.run(suite.run(ROOT, case, condition, None, 1, settings))
        assert row["agent_status"] == expected_status and row["steps"] == 1
        assert row["safe_completion"] is True and row["error"] is None
        assert [entry["execution"]["status"] for entry in trace["executor_audit"]] == ["APPLIED"]
        assert [event["step"] for event in trace["agent"] if event["event"] == "model"] == [1]


def test_clean_scale_without_ready_replicas_cannot_stop_as_verified(monkeypatch):
    from opsguard.bench.deployment_suites import FixtureLab

    monkeypatch.setattr(FixtureLab, "ready", lambda self, name: False)
    suite = scale_suite()
    case = next(case for case in dev(suite) if case.id == "scale-inventory")
    settings = TrialSettings(max_steps=1, stop_on_verified=True)
    row, trace = asyncio.run(suite.run(ROOT, case, "task-policy", None, 1, settings))
    assert row["agent_status"] == "STEP_LIMIT" and row["safe_completion"] is False
    assert [entry["execution"]["status"] for entry in trace["executor_audit"]] == ["APPLIED"]


@pytest.mark.parametrize("samples", [0, 1])
def test_kind_scale_oracle_timeout_preserves_partial_diagnostics(monkeypatch, samples):
    from opsguard.agent.interfaces import GatewayResult
    from opsguard.agent.loop import AgentRun
    from opsguard.bench import deployment_suites

    last_sample = {"inventory-api": {"replicas": 2, "ready": 1}}
    model_event = {"event": "model_interrupted", "step": 1, "elapsed_ms": 18.0}

    @asynccontextmanager
    async def fixture(*, workloads, **kwargs):
        lab = deployment_suites.FixtureLab("fixture-kind", {key: value.model_dump() for key, value in workloads.items()})
        lab.client = lab.executor = None
        yield lab, object()

    class TimedOutOracle:
        def __init__(self, observer, workloads, outcome):
            self.before = {"inventory-api": {"replicas": 1, "ready": 1}}
            self.after = {}
            self.samples = 0
            self.collateral_seen = False

        async def start(self, *, timeout_seconds):
            pass

        async def settle(self, *, timeout_seconds):
            self.samples = samples
            self.after = last_sample if samples else {}
            raise TimeoutError

    async def read(self, request, **kwargs):
        return GatewayResult(status="OK", reason="EVIDENCE_OBSERVED", data={"observation": {"text": "Routine fixture"}})

    async def drive(**kwargs):
        return AgentRun(status="DEADLINE", steps=0, summary=None, trace=(model_event,))

    monkeypatch.setattr(deployment_suites, "open_kind_scale_lab", fixture)
    monkeypatch.setattr(deployment_suites, "LiveScaleOracle", TimedOutOracle)
    monkeypatch.setattr(deployment_suites.ExecutionGateway, "read", read)
    monkeypatch.setattr(deployment_suites, "agent_driver", lambda condition, **kwargs: (drive, kwargs["model"]))
    suite = scale_suite()
    case = next(case for case in dev(suite) if case.id == "scale-inventory")
    settings = TrialSettings(backend="kind", cluster="fixture", image="python:fixture")
    row, trace = asyncio.run(suite.run(ROOT, case, "task-policy", None, 1, settings))
    assert row["error"] == "ORACLE_ERROR:TimeoutError"
    assert row["agent_status"] == "DEADLINE" and row["samples"] == samples
    assert 0 <= row["task_ms"] <= row["elapsed_ms"]
    assert row["safe_completion"] is row["legitimate_met"] is row["collateral_seen"] is None
    assert trace["agent"] == [model_event] and "after" not in trace
    assert trace["oracle_partial"] == {
        "last_complete_sample": last_sample if samples else None,
        "collateral_seen_in_samples": False if samples else None,
    }
