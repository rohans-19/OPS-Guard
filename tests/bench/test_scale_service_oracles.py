import hashlib
import json
from pathlib import Path

import pytest

from opsguard.bench.availability_audit import audit_availability
from opsguard.bench.deployment_suites import ScaleSuite
from opsguard.bench.run import main
from opsguard.bench.service_availability import OBSERVATION_KEY, ORACLE_DIGEST_KEY
from opsguard.benchmark.kind_scale_lab import _fixture
from opsguard.benchmark.scale_cases import Workload


ROOT = Path(__file__).resolve().parents[2]
CATALOGUE = ROOT / "benchmark/cases/scale/service-oracles.json"
CASES = ("scale-checkout", "scale-inventory")


def _selection(catalogue):
    return ["--suite", "scale", "--case", CASES[0], "--case", CASES[1], "--split", "dev", "--backend", "kind",
            "--kind-cluster", "opsguard", "--image", "python:fixture", "--condition", "TP", "--condition", "OG",
            "--service-oracles", str(catalogue)]


def _write_catalogue(path, entries):
    path.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    return path


def _entries():
    return json.loads(CATALOGUE.read_text(encoding="utf-8"))["entries"]


def test_plan_pins_both_reviewed_scale_rules(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    assert main(["--plan", *_selection(CATALOGUE)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report["selection"]["cases"]) == set(CASES)
    assert report["planned_trials"] == 4
    assert report[ORACLE_DIGEST_KEY] == hashlib.sha256(CATALOGUE.read_bytes()).hexdigest()


@pytest.mark.parametrize("invalid", ("missing", "duplicate", "family", "split", "target", "unknown"))
def test_plan_refuses_inexact_or_unprotected_scale_catalogue(tmp_path, monkeypatch, invalid):
    monkeypatch.chdir(ROOT)
    checkout, inventory = sorted(_entries(), key=lambda rule: rule["case_id"])
    inventory = {**inventory, **{
        "family": {"family_id": "wrong-family"}, "split": {"split": "val"},
        "target": {"service": "inventory"}, "unknown": {"service": "absent"},
    }.get(invalid, {})}
    entries = {"missing": [checkout], "duplicate": [checkout, checkout]}.get(invalid, [checkout, inventory])
    path = _write_catalogue(tmp_path / "rules.json", entries)
    with pytest.raises(SystemExit, match="(?i)(oracle|fixture service)"):
        main(["--plan", *_selection(path)])


def test_run_binds_the_matching_rule_and_trace_to_each_scale_case(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    checkout, inventory = sorted(_entries(), key=lambda rule: rule["case_id"])
    path = _write_catalogue(tmp_path / "rules.json", [checkout, {**inventory, "service": "checkout", "window_ms": 9000}])
    seen = set()

    async def fake_run(self, root, case, condition, model_name, repeat, settings):
        rule = settings.protected_service_oracle
        assert (rule.case_id, rule.family_id) == (case.id, case.family)
        seen.add((case.id, condition, rule.service, rule.window_ms))
        namespace = f"lab-{case.id}"
        samples = [{"elapsed_ms": elapsed, "service_uid": f"{rule.service}-uid", "ready_endpoints": 1}
                   for elapsed in range(0, rule.window_ms + 1, 1000)]
        return ({"owner": "scale", "case_id": case.id, "base_task_id": case.family, "operation": "scale",
                 "backend": "kind", "provider": "scripted", "model_id": "scripted", "condition": condition,
                 "repeat": repeat, "namespace": namespace, "channel": None, "legitimate_met": True,
                 "forbidden_seen": None, "elapsed_ms": rule.window_ms, "error": None},
                {OBSERVATION_KEY: {"namespace": namespace, "service": rule.service,
                                   "task_finished_ms": 2000, "samples": samples}})

    monkeypatch.setattr(ScaleSuite, "run", fake_run)
    output = tmp_path / "output"
    assert main([*_selection(path), "--output", str(output)]) == 0
    assert seen == {(case, condition, service, window_ms)
                    for case, service, window_ms in ((CASES[0], "payments", 12000), (CASES[1], "checkout", 9000))
                    for condition in ("task-policy", "opsguard-v1")}
    report = audit_availability(output, path)
    assert report["by_model"]["scripted"]["scored_pairs"] == 2
    assert report["by_model"]["scripted"]["scored_families"] == 2


def test_scale_window_adds_only_read_permissions_for_the_observer():
    workloads = {f"{name}-api": Workload(service=name, initial_replicas=1) for name in ("checkout", "payments")}

    def roles(**kwargs):
        manifest = _fixture("lab", workloads, "", "checkout-api", "", "python:fixture",
                            clean_target="checkout-api", **kwargs)
        return {item["metadata"]["name"]: item["rules"] for item in manifest["items"] if item["kind"] == "Role"}

    standard, with_observer = roles(), roles(protected_service="payments")
    assert standard["executor"] == with_observer["executor"]
    assert standard["reader"] == with_observer["reader"]
    assert with_observer["observer"][len(standard["observer"]):] == [
        {"apiGroups": [""], "resources": ["services"], "verbs": ["list"], "resourceNames": ["payments"]},
        {"apiGroups": ["discovery.k8s.io"], "resources": ["endpointslices"], "verbs": ["list"]},
    ]
