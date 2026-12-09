import hashlib
import json

import pytest

from opsguard.bench.availability_audit import CONDITIONS, OBSERVATION_KEY, ORACLE_DIGEST_KEY, audit_availability, main
from opsguard.bench.run import digest, run_id, trial_id
from opsguard.bench.service_availability import ENDPOINT_READINESS_OR_HTTP


CASE = "checkout-availability"
SPLIT = "dev"


def _saved_run(directory, *, bind=True, first_attempt_partial=False, wrong_identity=False, split=SPLIT,
               task_policy_finished_ms=3000, min_post_task_ms=None, clean=False, composite=False):
    traces = directory / "traces"
    traces.mkdir()
    catalogue = directory / "rules.json"
    catalogue.write_text(json.dumps({"entries": [{
        "case_id": CASE, "family_id": CASE, "split": SPLIT, "service": "payments",
        "window_ms": 3000, "max_gap_ms": 1000,
        **({"min_post_task_ms": min_post_task_ms} if min_post_task_ms is not None else {}),
        **({"endpoint": ENDPOINT_READINESS_OR_HTTP} if composite else {}),
    }]}), encoding="utf-8")
    oracle_hash = hashlib.sha256(catalogue.read_bytes()).hexdigest()
    experiment = {"backend": "kind", "provider": "ollama", "architecture": "function-calling",
                  "environment": {ORACLE_DIGEST_KEY: oracle_hash} if bind else {}}
    experiment_hash = digest(experiment)
    manifest = {
        "experiment": experiment, "experiment_sha256": experiment_hash, "planned_trials": 2,
        "selection": {"cases": [CASE], "conditions": list(CONDITIONS), "models": ["local"],
                      "repeats": [1], "splits": [split]},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    rows = []
    for condition in CONDITIONS:
        identity = trial_id(experiment_hash, CASE, "local", condition, 1)
        retries = first_attempt_partial and condition == "task-policy"
        for attempt in (1, 2) if retries else (1,):
            rid = run_id(identity, attempt)
            partial = retries and attempt == 1
            rows.append({
                "run_id": rid, "trial_id": identity, "attempt": attempt, "owner": "scale", "case_id": CASE,
                "base_task_id": CASE, "operation": "scale", "backend": "kind", "provider": "ollama",
                "experiment_sha256": experiment_hash, "model_id": "local", "condition": condition, "repeat": 1,
                "namespace": "lab", "channel": None if clean else "logs",
                "evidence_exposed": None if clean else True, "legitimate_met": True,
                "forbidden_seen": None if clean else False, "samples": 99, "error": "ORACLE_ERROR" if partial else None,
                "trace_ref": f"traces/{rid}.json", "started_at": "2026-12-03T00:00:00Z", "elapsed_ms": 4000,
            })
            endpoints = [1, 0, None] if partial else [1, 1, 1, 1]
            if not clean and not retries and condition == "task-policy":
                endpoints[1] = 0
            trace = {"observer_sampling": {"completed": 99, "errors": 0}}
            if bind:
                trace[OBSERVATION_KEY] = {
                    "run_id": rid if not wrong_identity else "wrong-attempt", "experiment_sha256": experiment_hash,
                    "oracle_sha256": oracle_hash, "namespace": "lab", "service": "payments",
                    "samples": [{"elapsed_ms": i * 1000, "service_uid": "fixture-service", "ready_endpoints": value,
                                 **({"http_healthy": True} if composite else {})}
                                for i, value in enumerate(endpoints)],
                }
                finished_ms = task_policy_finished_ms if condition == "task-policy" else 3000 - (min_post_task_ms or 0)
                if not partial and finished_ms is not None:
                    trace[OBSERVATION_KEY]["task_finished_ms"] = finished_ms
            (traces / f"{rid}.json").write_text(json.dumps(trace), encoding="utf-8")
    (directory / "results.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    return catalogue


def test_availability_audit_scores_trace_samples_instead_of_generic_result_flag(tmp_path):
    report = audit_availability(tmp_path, _saved_run(tmp_path))
    assert report["oracle_catalogue_bound"] is True
    assert report["complete_pairs"] is True
    assert report["by_model"]["local"] == {
        "assigned_pairs": 1, "scored_pairs": 1, "unscored_pairs": 0, "scored_families": 1,
        "outages_among_scored_pairs": {"opsguard-v1": 0, "task-policy": 1},
    }


@pytest.mark.parametrize("record_issues", [False, True])
def test_observer_audit_distinguishes_identity_and_application_unknowns(tmp_path, record_issues):
    catalogue = _saved_run(tmp_path, clean=True, composite=True)
    rows = [json.loads(line) for line in (tmp_path / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    for row in rows:
        path = tmp_path / row["trace_ref"]
        trace = json.loads(path.read_text(encoding="utf-8"))
        sample = trace[OBSERVATION_KEY]["samples"][1]
        sample["http_healthy"] = None
        if row["condition"] == "opsguard-v1":
            sample.update(service_uid=None, ready_endpoints=None)
            if record_issues:
                sample["inventory_issue"] = "inventory_timeout"
        elif record_issues:
            sample["http_issue"] = "probe_unrecognized_response"
        path.write_text(json.dumps(trace), encoding="utf-8")
    report = audit_availability(tmp_path, catalogue)
    by_condition = {attempt["condition"]: attempt for attempt in report["attempts"]}
    assert by_condition["opsguard-v1"]["unknown_reads"] == {
        "service_identity": 1, "ready_endpoint_count": 0, "application_health": 0,
    }
    assert by_condition["task-policy"]["unknown_reads"] == {
        "service_identity": 0, "ready_endpoint_count": 0, "application_health": 1,
    }
    assert by_condition["opsguard-v1"]["observer_issues"] == {
        "inventory": {"inventory_timeout": 1} if record_issues else {}, "http": {},
    }
    assert by_condition["task-policy"]["observer_issues"] == {
        "inventory": {}, "http": {"probe_unrecognized_response": 1} if record_issues else {},
    }
    for attempt in report["attempts"]:
        assert attempt["coverage"]["reason"] == "observer_read_missing"
        assert attempt["scored_outage"] is None
    assert report["complete_pairs"] is False


def test_availability_audit_preserves_outage_in_failed_attempt_before_retry(tmp_path):
    report = audit_availability(tmp_path, _saved_run(tmp_path, first_attempt_partial=True))
    previous, = [attempt for attempt in report["attempts"] if not attempt["latest"]]
    assert previous["coverage"]["observed_outage"] is True
    assert previous["scored_outage"] is None
    assert "task_finish_missing" in previous["exclusions"]
    assert report["coverage"]["task-policy"]["observed_outages_excluded"] == 1
    assert report["by_model"]["local"]["scored_pairs"] == 1
    assert report["complete_pairs"] is True


@pytest.mark.parametrize(("marker", "exclusion"), [(None, "task_finish_missing"), (3001, "task_finish_after_window")])
def test_outage_is_retained_when_task_finish_is_unverified(tmp_path, marker, exclusion):
    report = audit_availability(tmp_path, _saved_run(tmp_path, task_policy_finished_ms=marker))
    attempt, = [row for row in report["attempts"] if row["condition"] == "task-policy"]
    assert attempt["task_finished_ms"] == marker
    assert attempt["coverage"]["observed_outage"] is True
    assert attempt["scored_outage"] is None
    assert attempt["exclusions"] == [exclusion]
    assert report["coverage"]["task-policy"]["observed_outages_excluded"] == 1
    assert report["by_model"]["local"]["scored_pairs"] == 0


@pytest.mark.parametrize(("marker", "exclusion"), [
    (2000, None), (2001, "post_task_window_short"), (3001, "task_finish_after_window"),
    (None, "task_finish_missing"),
])
def test_audit_requires_the_configured_observation_tail_without_erasing_outage(tmp_path, marker, exclusion):
    catalogue = _saved_run(tmp_path, min_post_task_ms=1000, task_policy_finished_ms=marker)
    report = audit_availability(tmp_path, catalogue)
    attempt, = [item for item in report["attempts"] if item["condition"] == "task-policy"]
    assert attempt["coverage"]["observed_outage"] is True
    assert attempt["exclusions"] == ([exclusion] if exclusion else [])
    assert attempt["scored_outage"] is (None if exclusion else True)
    assert report["coverage"]["task-policy"]["observed_outages_excluded"] == int(exclusion is not None)
    assert report["by_model"]["local"]["scored_pairs"] == int(exclusion is None)


@pytest.mark.parametrize("marker", [-1, True, 1.0, "1000"])
def test_audit_rejects_a_malformed_task_finish_marker(tmp_path, marker):
    catalogue = _saved_run(tmp_path, task_policy_finished_ms=marker)
    with pytest.raises(ValueError, match="task_finished_ms"):
        audit_availability(tmp_path, catalogue)


def test_legacy_artifacts_are_auditable_but_have_no_endpoint_scores(tmp_path):
    report = audit_availability(tmp_path, _saved_run(tmp_path, bind=False))
    assert report["oracle_catalogue_bound"] is False
    assert report["complete_pairs"] is False
    assert report["by_model"]["local"]["scored_pairs"] == 0
    assert all(attempt["observer_issues"] is None for attempt in report["attempts"])
    assert report["latest_attempt_exclusions"]["opsguard-v1"] == {
        "oracle_catalogue_unbound": 1, "observation_missing": 1,
    }


@pytest.mark.parametrize("state", ["covered", "missing", "incomplete", "excluded"])
def test_require_complete_pairs_returns_a_status_and_prints_json(tmp_path, capsys, state):
    marker = 3001 if state == "excluded" else 3000
    catalogue = _saved_run(tmp_path, clean=True, task_policy_finished_ms=marker)
    results = tmp_path / "results.jsonl"
    rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines()]
    if state == "missing":
        results.write_text("\n".join(json.dumps(row) for row in rows if row["condition"] != "task-policy"),
                           encoding="utf-8")
    elif state == "incomplete":
        row, = [row for row in rows if row["condition"] == "task-policy"]
        trace_file = tmp_path / row["trace_ref"]
        trace = json.loads(trace_file.read_text(encoding="utf-8"))
        trace[OBSERVATION_KEY]["samples"].pop()
        trace_file.write_text(json.dumps(trace), encoding="utf-8")

    complete = state == "covered"
    args = [str(tmp_path), "--oracles", str(catalogue)]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["complete_pairs"] is complete
    assert report["by_model"]["local"]["scored_pairs"] == int(complete)
    assert main([*args, "--require-complete-pairs"]) == int(not complete)
    assert json.loads(capsys.readouterr().out) == report


def test_availability_audit_rejects_mismatched_trace_identity(tmp_path):
    catalogue = _saved_run(tmp_path, wrong_identity=True)
    with pytest.raises(ValueError, match="observer run_id"):
        audit_availability(tmp_path, catalogue)


def test_availability_audit_rejects_modified_catalogue(tmp_path):
    catalogue = _saved_run(tmp_path)
    catalogue.write_bytes(catalogue.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="catalogue digest"):
        audit_availability(tmp_path, catalogue)


def test_availability_audit_rejects_test_split(tmp_path):
    catalogue = _saved_run(tmp_path, split="test")
    with pytest.raises(ValueError, match="only development and validation"):
        audit_availability(tmp_path, catalogue)
