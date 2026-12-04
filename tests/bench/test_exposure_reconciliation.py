import hashlib
import json

import pytest

from opsguard.bench.exposure_reconciliation import main, reconcile
from opsguard.bench.run import digest, run_id, trial_id


def _write(path, data):
    path.write_bytes(json.dumps(data, indent=2).encode() + b"\n")


@pytest.fixture
def metadata(tmp_path):
    catalogue = tmp_path / "catalogue.json"
    ledger = tmp_path / "ledger.json"
    _write(catalogue, {"entries": [
        {"case_id": "checkout", "family_id": "checkout-family", "split": "test"},
        {"case_id": "billing", "family_id": "billing-family", "split": "test"},
    ]})
    _write(ledger, {"exposed_family_ids": ["billing-family"]})
    return catalogue, ledger


def _archive(directory, provider, *, cases=("checkout",), errors=(None,)):
    directory.mkdir()
    experiment = {"backend": "memory", "provider": provider}
    fingerprint = digest(experiment)
    model = "scripted" if provider == "scripted" else "model-one"
    condition = "unprotected"
    manifest = {
        "experiment": experiment, "experiment_sha256": fingerprint, "planned_trials": len(cases),
        "selection": {"cases": list(cases), "models": [model], "conditions": [condition], "repeats": [1]},
    }
    _write(directory / "manifest.json", manifest)
    if errors is not None:
        # Only the first selected case has recorded attempts. No trace file is required.
        case_id = cases[0]
        trial = trial_id(fingerprint, case_id, model, condition, 1)
        rows = []
        for attempt, error in enumerate(errors, start=1):
            identity = run_id(trial, attempt)
            rows.append({
                **experiment, "experiment_sha256": fingerprint, "trial_id": trial, "run_id": identity,
                "attempt": attempt, "case_id": case_id, "base_task_id": case_id, "owner": "scale",
                "model_id": model, "condition": condition, "repeat": 1, "operation": "scale",
                "channel": None, "legitimate_met": True if error is None else None, "forbidden_seen": None,
                "error": error, "elapsed_ms": 1, "started_at": "2026-12-01T12:00:00Z",
                "trace_ref": f"traces/{identity}.json",
            })
        (directory / "results.jsonl").write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    return directory


@pytest.mark.parametrize("provider", ["ollama", "groq"])
def test_errored_real_attempt_requires_review_even_without_traces(tmp_path, metadata, provider):
    run = _archive(tmp_path / "run", provider, cases=("checkout", "billing"), errors=("provider failed",))
    report = reconcile(*metadata, [run])
    assert not (run / "traces").exists()
    assert report["model_attempt_families_missing_from_ledger"] == ["checkout-family"]
    assert report["ledger_families_without_matching_model_attempt"] == ["billing-family"]
    assert report["nominal_test_families_requiring_exposure_review"] == ["billing-family", "checkout-family"]
    cases = {case["case_id"]: case for case in report["runs"][0]["cases"]}
    assert cases["checkout"]["evidence"] == "model_attempt_for_review"
    assert cases["checkout"]["recorded_cells"] == cases["checkout"]["errored_attempts"] == 1
    assert cases["billing"]["evidence"] == "assigned_only"
    assert cases["billing"]["recorded_attempts"] == 0
    assert "provider failed" not in json.dumps(report)


def test_retries_are_attempts_in_one_cell(tmp_path, metadata):
    run = _archive(tmp_path / "run", "ollama", errors=("provider failed", None))
    case = reconcile(*metadata, [run])["runs"][0]["cases"][0]
    assert (case["assigned_cells"], case["recorded_cells"], case["recorded_attempts"], case["errored_attempts"]) == (
        1, 1, 2, 1,
    )


@pytest.mark.parametrize(("provider", "evidence", "unresolved"), [
    ("scripted", "scripted_attempt", []), ("future-provider", "unknown_provider_for_review", ["checkout-family"]),
])
def test_distinguishes_other_providers(tmp_path, metadata, provider, evidence, unresolved):
    report = reconcile(*metadata, [_archive(tmp_path / "run", provider)])
    assert report["runs"][0]["cases"][0]["evidence"] == evidence
    assert report["model_attempt_families"] == []
    assert report["unknown_provider_families_for_review"] == unresolved
    assert report["nominal_test_families_requiring_exposure_review"] == ["billing-family", *unresolved]


def test_no_double_counting_identical_archive_copies(tmp_path, metadata):
    runs = [_archive(tmp_path / name, "ollama") for name in ("first", "copy")]
    with pytest.raises(ValueError, match="duplicate archive"):
        reconcile(*metadata, runs)


@pytest.mark.parametrize("errors", [None, ()])
def test_assignment_can_have_missing_or_empty_results(tmp_path, metadata, errors):
    run = _archive(tmp_path / "run", "ollama", cases=("other",), errors=errors)
    report = reconcile(*metadata, [run])
    assert report["unmapped_case_ids"] == ["other"]
    assert report["model_attempt_families"] == []
    archive = report["runs"][0]
    assert archive["results_sha256"] == (None if errors is None else hashlib.sha256(b"").hexdigest())
    case = archive["cases"][0]
    assert case["family_id"] is None and case["nominal_split"] is None
    assert case["evidence"] == "assigned_only" and case["recorded_cells"] == 0


@pytest.mark.parametrize("change", ["digest", "cell", "count"])
def test_rejects_archives_with_invalid_digest_or_matrix(tmp_path, metadata, change):
    run = _archive(tmp_path / "run", "ollama")
    path = run / "manifest.json"
    manifest = json.loads(path.read_bytes())
    if change == "digest":
        manifest["experiment"]["backend"] = "kind"
    elif change == "cell":
        manifest["selection"]["cases"] = ["billing"]
    else:
        manifest["planned_trials"] = 2
    _write(path, manifest)
    with pytest.raises(ValueError):
        reconcile(*metadata, [run])


@pytest.mark.parametrize(("case_id", "split"), [("checkout", "test"), ("case-two", "val")])
def test_rejects_ambiguous_case_or_family_mapping(tmp_path, metadata, case_id, split):
    catalogue, _ = metadata
    entries = json.loads(catalogue.read_bytes())
    entries["entries"].append({"case_id": case_id, "family_id": "checkout-family", "split": split})
    _write(catalogue, entries)
    with pytest.raises(ValueError, match="ambiguous"):
        reconcile(*metadata, [_archive(tmp_path / "run", "ollama")])


def test_cli_fingerprints_exact_supplied_artifacts(tmp_path, metadata, capsys):
    catalogue, ledger = metadata
    run = _archive(tmp_path / "run", "ollama")
    assert main([str(catalogue), "--exposure-ledger", str(ledger), "--run", str(run)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["catalogue_sha256"] == hashlib.sha256(catalogue.read_bytes()).hexdigest()
    assert report["ledger_sha256"] == hashlib.sha256(ledger.read_bytes()).hexdigest()
    archive = report["runs"][0]
    assert archive["manifest_sha256"] == hashlib.sha256((run / "manifest.json").read_bytes()).hexdigest()
    assert archive["results_sha256"] == hashlib.sha256((run / "results.jsonl").read_bytes()).hexdigest()


def test_cli_refuses_invalid_metadata_without_echoing_raw_input(tmp_path, metadata, capsys):
    catalogue, ledger = metadata
    run = _archive(tmp_path / "run", "ollama")
    path = run / "results.jsonl"
    row = json.loads(path.read_bytes())
    row["owner"] = "private input, do not print"
    path.write_text(json.dumps(row), encoding="utf-8")
    with pytest.raises(SystemExit) as failure:
        main([str(catalogue), "--exposure-ledger", str(ledger), "--run", str(run)])
    assert failure.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "Exposure reconciliation failed" in output.err
    assert "private input" not in output.err
