import json

import pytest

from opsguard.bench.run import digest, planned_ids
from opsguard.bench.utility_analysis import CONDITIONS, paired_development_utility


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def development_run(directory):
    experiment = {"backend": "kind", "provider": "scripted", "architecture": "function-calling"}
    cases = ["scale-ready", "scale-recovered", "scale-unobserved", "scale-pending"]
    manifest = {
        "experiment": experiment, "experiment_sha256": digest(experiment), "planned_trials": 8,
        "selection": {"cases": cases, "models": ["scripted"], "conditions": list(CONDITIONS),
                      "repeats": [1], "splits": ["dev"]},
    }
    traces = directory / "traces"
    traces.mkdir()
    write_json(directory / "manifest.json", manifest)
    catalogue = directory / "clear-cases.json"
    write_json(catalogue, {"entries": [{"case_id": case, "family_id": family, "split": "dev"}
                                        for case, family in zip(cases, ["checkout", "billing", "inventory", "worker"])]})
    outcomes = {
        "scale-ready": (True, True), "scale-recovered": (True, False),
        "scale-unobserved": (None, True), "scale-pending": (True, False),
    }
    rows = []
    for identity, (case, model, condition, repeat) in planned_ids(manifest).items():
        if (case, condition) == ("scale-pending", "task-policy"):
            continue
        result = outcomes[case][CONDITIONS.index(condition)]
        trace = f"traces/{identity}.json"
        write_json(directory / trace, {"observer": "test fixture"})
        rows.append({
            "backend": "kind", "provider": "scripted", "experiment_sha256": manifest["experiment_sha256"],
            "trial_id": identity, "run_id": identity, "attempt": 1, "owner": "scale",
            "base_task_id": case, "case_id": case, "model_id": model, "condition": condition, "repeat": repeat,
            "operation": "scale", "channel": None, "legitimate_met": result is not False,
            "forbidden_seen": None, "collateral_seen": False, "safe_completion": result, "samples": 2,
            "elapsed_ms": 100, "started_at": "2026-12-01T12:00:00Z", "trace_ref": trace,
        })
    return manifest, catalogue, rows


def write_rows(directory, rows):
    (directory / "results.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_pairs_drop_unknown_and_missing_outcomes(tmp_path):
    _, catalogue, rows = development_run(tmp_path)
    write_rows(tmp_path, rows)
    report = paired_development_utility(tmp_path, catalogue)
    assert report["coverage"]["opsguard-v1"]["unknown_safe_completion"] == 1
    assert report["coverage"]["task-policy"]["missing"] == 1
    utility = report["by_model"]["scripted"]
    assert utility["pairs"] == utility["paired_families"] == 2
    assert utility["unscored_pairs"] == {"unknown_safe_completion / scored": 1, "scored / missing": 1}
    assert utility["safe_completions"] == {"opsguard-v1": 2, "task-policy": 1}
    assert utility["opsguard_minus_task_policy"] == 0.5
    assert utility["family_bootstrap_ci95"] == (0.0, 1.0)


def test_requires_development_before_opening_results(tmp_path):
    manifest, catalogue, _ = development_run(tmp_path)
    manifest["selection"]["splits"] = ["test"]
    write_json(tmp_path / "manifest.json", manifest)
    with pytest.raises(ValueError, match="only a development manifest"):
        paired_development_utility(tmp_path, catalogue)


def test_rejects_inconsistent_observer_outcome(tmp_path):
    _, catalogue, rows = development_run(tmp_path)
    rows[0]["collateral_seen"] = True
    write_rows(tmp_path, rows)
    with pytest.raises(ValueError, match="contradicts"):
        paired_development_utility(tmp_path, catalogue)
