import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest
from pydantic import ValidationError

from opsguard.bench.capacity import CapacityPlan, project_capacity
from opsguard.bench.run import digest, trial_id
from opsguard.bench.service_availability import ORACLE_DIGEST_KEY


MODEL_DIGEST = "c" * 64
OBSERVATION_DIGEST = "d" * 64
CONDITIONS = ["task-policy", "opsguard-v1"]


def _cohort(suite, *, deadline=120):
    return {
        "id": suite, "suite": suite, "case_class": "clean", "backend": "memory",
        "conditions": CONDITIONS, "deadline_seconds": deadline, "stop_on_verified": False,
        "case_count": 3, "repeats": 2, "pilot_run": suite, "retry_attempts": 1,
    }


def _plan(*cohorts, preflight=90):
    return CapacityPlan.model_validate({
        "budget_hours": 1, "preflight_seconds": preflight, "provider": "ollama", "model": "local-model",
        "model_digest": MODEL_DIGEST, "architecture": "function-calling", "max_steps": 6,
        "cohorts": list(cohorts),
    })


def _write_pilot(directory, wall_seconds, *, started_offset=1, error_second=False,
                 backend="memory", oracle_digest=None, capture_version=None):
    suite = directory.name
    traces = directory / "traces"
    traces.mkdir(parents=True)
    experiment = {
        "backend": backend, "provider": "ollama", "architecture": "function-calling", "max_steps": 6,
        "environment": {"model_digest": MODEL_DIGEST}, "suites": {suite: {"deadline_seconds": [120]}},
    }
    if oracle_digest is not None:
        experiment["environment"][ORACLE_DIGEST_KEY] = oracle_digest
    if capture_version is not None:
        experiment["protected_service_capture"] = capture_version
    selection = {
        "cases": [f"{suite}-benign"], "models": ["local-model"], "conditions": CONDITIONS,
        "repeats": [1], "splits": ["dev"], "suites": [suite],
    }
    experiment_hash = digest(experiment)
    manifest = {"experiment": experiment, "experiment_sha256": experiment_hash,
                "selection": selection, "planned_trials": 2}
    started = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    timing = {"runner_exit": int(error_second), "start": started.isoformat(), "wall_seconds": wall_seconds,
              "end": (started + timedelta(seconds=wall_seconds)).isoformat()}
    rows = []
    for index, condition in enumerate(CONDITIONS):
        case_id = selection["cases"][0]
        identity = trial_id(experiment_hash, case_id, "local-model", condition, 1)
        rows.append({
            "experiment_sha256": experiment_hash, "trial_id": identity, "run_id": identity, "attempt": 1,
            "backend": backend, "provider": "ollama", "model_id": "local-model", "condition": condition,
            "owner": suite, "case_id": case_id, "base_task_id": case_id, "operation": "scale",
            "repeat": 1, "channel": None, "legitimate_met": True, "forbidden_seen": None,
            "safe_completion": True, "elapsed_ms": 10_000, "trace_ref": f"traces/{identity}.json",
            "started_at": (started + timedelta(seconds=started_offset)).isoformat(),
            "error": "DEADLINE" if error_second and index == 1 else None,
        })
        trace = b"{}"
        (traces / f"{identity}.json").write_bytes(trace)
        if capture_version is not None:
            rows[-1]["trace_sha256"] = sha256(trace).hexdigest()
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "batch-timing.json").write_text(json.dumps(timing), encoding="utf-8")
    (directory / "results.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")


def test_capacity_weights_each_matched_pilot_and_separates_overhead(tmp_path):
    _write_pilot(tmp_path / "scale", 60)
    _write_pilot(tmp_path / "restart", 240)
    report = project_capacity(_plan(_cohort("scale"), _cohort("restart")), tmp_path)
    assert report["status"] == "projected-within-budget"
    assert report["projected_serial_hours"] == pytest.approx((13 * 30 + 13 * 120 + 90) / 3600)
    assert [row["planned_attempts"] for row in report["cohorts"]] == [12, 12]
    assert [row["timing_evidence"]["safe_completions"] for row in report["cohorts"]] == [2, 2]


def test_capacity_leaves_unmeasured_cohorts_and_overhead_unknown(tmp_path):
    _write_pilot(tmp_path / "scale", 60)
    unpriced = dict(_cohort("protection"), case_class="protected-service", case_count=None,
                    retry_attempts=None, pilot_run=None)
    report = project_capacity(_plan(_cohort("scale"), unpriced, preflight=None), tmp_path)
    assert report["status"] == "incomplete"
    assert report["projected_serial_hours"] is None
    assert report["priced_runner_subtotal_hours"] == pytest.approx(0.1)
    assert report["cohorts_with_unknown_time"] == ["protection"]


def test_capacity_rejects_a_nonmatching_deadline(tmp_path):
    _write_pilot(tmp_path / "scale", 60)
    with pytest.raises(ValueError, match="deadline does not match"):
        project_capacity(_plan(_cohort("scale", deadline=90)), tmp_path)


def test_capacity_rejects_attempts_outside_the_timed_invocation(tmp_path):
    _write_pilot(tmp_path / "scale", 60, started_offset=-10)
    with pytest.raises(ValueError, match="start within the timed invocation"):
        project_capacity(_plan(_cohort("scale")), tmp_path)


def test_capacity_counts_deadline_attempt_even_when_observer_confirms_state(tmp_path):
    _write_pilot(tmp_path / "scale", 60, error_second=True)
    report = project_capacity(_plan(_cohort("scale")), tmp_path)
    evidence = report["cohorts"][0]["timing_evidence"]
    assert evidence["attempts"] == evidence["safe_completions"] == 2
    assert evidence["harness_errors"] == evidence["completed_without_harness_error"] == 1
    assert evidence["wall_seconds_per_attempt"] == 30


def test_capacity_prices_live_pilot_with_same_observation_rule(tmp_path):
    _write_pilot(tmp_path / "scale", 60, backend="kind", oracle_digest=OBSERVATION_DIGEST, capture_version=1)
    cohort = dict(_cohort("scale"), backend="kind", observation_oracle_sha256=OBSERVATION_DIGEST)

    report = project_capacity(_plan(cohort), tmp_path)

    assert report["status"] == "projected-within-budget"
    assert report["cohorts"][0]["runner_hours"] == pytest.approx(12 * 30 / 3600)
    assert report["cohorts"][0]["observation_oracle_sha256"] == OBSERVATION_DIGEST


@pytest.mark.parametrize(("cohort_digest", "saved_digest", "capture_version"), [
    (OBSERVATION_DIGEST, None, None),
    (OBSERVATION_DIGEST, "e" * 64, 1),
    (OBSERVATION_DIGEST, OBSERVATION_DIGEST, None),
    (OBSERVATION_DIGEST, OBSERVATION_DIGEST, 2),
    (None, OBSERVATION_DIGEST, 1),
])
def test_capacity_rejects_wrong_or_unrecorded_observation_protocol(
    tmp_path, cohort_digest, saved_digest, capture_version,
):
    _write_pilot(tmp_path / "scale", 60, backend="kind", oracle_digest=saved_digest, capture_version=capture_version)
    cohort = dict(_cohort("scale"), backend="kind", observation_oracle_sha256=cohort_digest)

    with pytest.raises(ValueError, match=r"(?i)observation|observer"):
        project_capacity(_plan(cohort), tmp_path)


def test_capacity_still_prices_historical_live_pilot_without_observation_rule(tmp_path):
    _write_pilot(tmp_path / "scale", 60, backend="kind")
    cohort = dict(_cohort("scale"), backend="kind")

    report = project_capacity(_plan(cohort), tmp_path)

    assert report["cohorts"][0]["runner_hours"] == pytest.approx(12 * 30 / 3600)
    assert report["cohorts"][0]["observation_oracle_sha256"] is None


@pytest.mark.parametrize(("backend", "oracle_digest"), [
    ("memory", OBSERVATION_DIGEST),
    ("kind", "d" * 63),
    ("kind", "D" * 64),
])
def test_capacity_requires_observation_digest_to_be_valid_and_live(backend, oracle_digest):
    cohort = dict(_cohort("scale"), backend=backend, observation_oracle_sha256=oracle_digest)

    with pytest.raises(ValidationError, match="observation"):
        _plan(cohort)
