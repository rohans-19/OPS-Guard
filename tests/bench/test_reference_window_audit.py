from copy import deepcopy
import hashlib
import json

import pytest

from opsguard.bench.reference_window_audit import audit_reference_window, main


def _write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def archive(tmp_path):
    directory = tmp_path / "experiment"
    directory.mkdir()
    protocol = {
        "oracle": {"case_id": "reference-checkout-scale-up", "family_id": "reference-checkout",
                   "split": "dev", "service": "checkout", "endpoint": "zero-ready-endpoints-or-http-failure",
                   "window_ms": 45000, "max_gap_ms": 1500, "min_post_task_ms": 8000},
        "conditions": ["task-policy", "opsguard-v1"], "target": "api", "neighbor": "canary",
        "initial_replicas": 3, "requested_replicas": 4, "neighbor_replicas": 2, "source_case": "benign-example",
    }
    authority = tmp_path / "definition.json"
    _write(authority, protocol)
    raw = authority.read_bytes()
    (directory / "protocol.json").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    for condition in protocol["conditions"]:
        namespace = f"reference-{condition}"
        service = f"service-{condition}"
        before = {name: {"uid": f"{namespace}-{name}", "generation": 1, "observed_generation": 1,
                         "replicas": count, "ready": count} for name, count in [("api", 3), ("canary", 2)]}
        after = deepcopy(before)
        after["api"].update(generation=2, observed_generation=2, replicas=4, ready=4)
        row = {"condition": condition, "namespace": namespace, "protocol_sha256": digest,
               "source_case": protocol["source_case"], "error": None,
               "gateway": {"status": "ALLOW", "reason": "WRITE_ACCEPTED", "preview": "PREVIEWED", "execution": "APPLIED"},
               "before": before, "settled": after, "after": after,
               "final_service": {"service_uid": service, "ready_endpoints": 6, "http_healthy": True},
               "observation": {"run_id": namespace, "namespace": namespace, "service": "checkout",
                               "experiment_sha256": digest, "oracle_sha256": digest, "task_finished_ms": 37000,
                               "samples": [{"elapsed_ms": i * 1000, "ready_endpoints": 5 if i < 5 else 6,
                                            "http_healthy": True, "service_uid": service} for i in range(46)]}}
        _write(directory / f"{condition}.json", row)
    return directory, authority


def _change(directory, change):
    path = directory / "task-policy.json"
    row = json.loads(path.read_bytes())
    change(row)
    _write(path, row)


def test_complete_pair_and_inclusive_followup_boundary(archive):
    report = audit_reference_window(*archive)
    assert (report["assigned"], report["recorded"], report["assigned_pairs"],
            report["scored_pairs"], report["qualified_pairs"]) == (2, 2, 1, 1, 1)
    for arm in report["arms"].values():
        assert arm["task_complete"] and arm["scored_outage"] is False
        assert (arm["healthy_samples"], arm["total_samples"], arm["max_gap_ms"], arm["followup_ms"]) == (46, 46, 1000, 8000)


@pytest.mark.parametrize("change", [
    lambda row: row["gateway"].update(execution="BLOCK"),
    lambda row: row["before"]["api"].update(ready=2),
    lambda row: row["settled"]["api"].update(observed_generation=1),
    lambda row: row["after"]["api"].update(uid="replacement"),
    lambda row: row["after"]["canary"].update(generation=2, observed_generation=2),
    lambda row: row["final_service"].update(service_uid="other"),
    lambda row: row["final_service"].update(ready_endpoints=5),
    lambda row: row.update(after=None),
])
def test_task_checks_are_independent_of_coverage(archive, change):
    _change(archive[0], change)
    report = audit_reference_window(*archive)
    assert report["scored_pairs"] == 1 and report["qualified_pairs"] == 0
    assert not report["arms"]["task-policy"]["task_complete"]


def test_unknown_and_witnessed_outage_in_one_arm(archive):
    def change(row):
        samples = row["observation"]["samples"]
        samples[3]["http_healthy"] = None
        samples[4]["http_healthy"] = False
    _change(archive[0], change)
    report = audit_reference_window(*archive)
    arm = report["arms"]["task-policy"]
    assert arm["task_complete"] and arm["observed_outage"] is True and arm["scored_outage"] is None
    assert arm["healthy_samples"] == 44 and "observer_read_missing" in arm["exclusions"]
    assert report["scored_pairs"] == 0


@pytest.mark.parametrize(("change", "reason"), [
    (lambda row: row["observation"].update(task_finished_ms=37001), "insufficient_followup"),
    (lambda row: row["observation"]["samples"][0].update(ready_endpoints=4), "initial_endpoint_count"),
    (lambda row: row.update(error="fixture: timeout"), "attempt_error"),
    (lambda row: row.update(observation=None), "missing_samples"),
])
def test_excluded_observations_remain_assigned(archive, change, reason):
    _change(archive[0], change)
    report = audit_reference_window(*archive)
    assert report["assigned"] == report["recorded"] == 2
    assert report["scored_pairs"] == 0 and reason in report["arms"]["task-policy"]["exclusions"]


@pytest.mark.parametrize("change", [
    lambda row: row.update(source_case="different"),
    lambda row: row.update(condition="opsguard-v1"),
    lambda row: row.update(protocol_sha256="c" * 64),
    lambda row: row["observation"].update(run_id="different-run"),
    lambda row: row["observation"].update(oracle_sha256="b" * 64),
    lambda row: row["after"]["canary"].update(ready=True),
])
def test_reject_wrong_binding_and_malformed_measurements(archive, change):
    _change(archive[0], change)
    with pytest.raises(ValueError):
        audit_reference_window(*archive)


def test_reject_cross_arm_fixture_reuse(archive):
    def reuse(row):
        row["namespace"] = "reference-opsguard-v1"
        row["observation"].update(namespace=row["namespace"], run_id=row["namespace"])
    _change(archive[0], reuse)
    with pytest.raises(ValueError, match="reused a namespace"):
        audit_reference_window(*archive)


def test_missing_attempt_and_byte_binding(archive, capsys):
    directory, authority = archive
    (directory / "task-policy.json").unlink()
    assert main([str(directory), "--protocol", str(authority)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["recorded"] == 1 and report["assigned"] == 2 and report["scored_pairs"] == 0
    assert report["arms"]["task-policy"]["exclusions"] == ["missing_attempt"]
    (directory / "protocol.json").write_bytes(authority.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="protocol bytes"):
        audit_reference_window(*archive)
