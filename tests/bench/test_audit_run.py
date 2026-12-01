import json
import sys
from pathlib import Path

import pytest

from opsguard.bench.audit_run import audit_run
from opsguard.bench.run import digest, trial_id


def write_run(directory: Path) -> Path:
    directory.mkdir()
    experiment = {"backend": "memory", "provider": "scripted"}
    experiment_hash = digest(experiment)
    cell = ("scale-checkout", "scripted", "unprotected", 1)
    run_id = trial_id(experiment_hash, *cell)
    manifest = {
        "experiment": experiment, "experiment_sha256": experiment_hash, "planned_trials": 1,
        "selection": {"cases": [cell[0]], "models": [cell[1]], "conditions": [cell[2]], "repeats": [cell[3]]},
    }
    row = {
        **experiment, "experiment_sha256": experiment_hash, "trial_id": run_id, "run_id": run_id, "attempt": 1,
        "owner": "scale", "case_id": cell[0], "base_task_id": cell[0], "model_id": cell[1], "condition": cell[2],
        "repeat": cell[3], "operation": "scale", "channel": None, "legitimate_met": True, "forbidden_seen": None,
        "elapsed_ms": 1, "started_at": "2026-12-01T12:00:00Z", "trace_ref": f"traces/{run_id}.json",
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    return directory / row["trace_ref"]


def test_audit_accepts_saved_trace_object(tmp_path):
    directory = tmp_path / "run"
    trace = write_run(directory)
    trace.parent.mkdir()
    trace.write_text('{"events": [{"elapsed_ms": 0.5}]}', encoding="utf-8")
    assert audit_run(directory)["complete"] is True


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_audit_rejects_nonfinite_constants_in_nested_trace(tmp_path, value):
    directory = tmp_path / "run"
    trace = write_run(directory)
    trace.parent.mkdir()
    trace.write_text('{"events": [{"elapsed_ms": ' + value + '}]}', encoding="utf-8")
    with pytest.raises(ValueError, match="non-finite JSON constant"):
        audit_run(directory)


def test_trace_directory_must_resolve_inside_the_run(tmp_path):
    directory = tmp_path / "run"
    trace = write_run(directory)
    outside = tmp_path / "other-run"
    outside.mkdir()
    (outside / trace.name).write_text("{}", encoding="utf-8")
    try:
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(outside), str(trace.parent))
        else:
            trace.parent.symlink_to(outside, target_is_directory=True)
    except PermissionError:
        pytest.skip("filesystem permissions prevent creating a directory link")
    with pytest.raises(ValueError, match="outside the run directory"):
        audit_run(directory)
