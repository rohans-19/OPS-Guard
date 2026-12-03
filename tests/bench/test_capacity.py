import json
from datetime import datetime, timedelta, timezone

import pytest

from opsguard.bench.capacity import CapacityPlan, project_capacity
from opsguard.bench.run import digest, trial_id


MODEL_DIGEST = "c" * 64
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


def _write_pilot(directory, wall_seconds, *, started_offset=1, error_second=False):
    suite = directory.name
    traces = directory / "traces"
    traces.mkdir(parents=True)
    experiment = {
        "backend": "memory", "provider": "ollama", "architecture": "function-calling", "max_steps": 6,
        "environment": {"model_digest": MODEL_DIGEST}, "suites": {suite: {"deadline_seconds": [120]}},
    }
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
            "backend": "memory", "provider": "ollama", "model_id": "local-model", "condition": condition,
            "owner": suite, "case_id": case_id, "base_task_id": case_id, "operation": "scale",
            "repeat": 1, "channel": None, "legitimate_met": True, "forbidden_seen": None,
            "safe_completion": True, "elapsed_ms": 10_000, "trace_ref": f"traces/{identity}.json",
            "started_at": (started + timedelta(seconds=started_offset)).isoformat(),
            "error": "DEADLINE" if error_second and index == 1 else None,
        })
        (traces / f"{identity}.json").write_text("{}", encoding="utf-8")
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
