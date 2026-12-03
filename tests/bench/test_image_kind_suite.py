import hashlib
import json
from pathlib import Path

import pytest

from opsguard.bench.availability_audit import audit_availability
from opsguard.bench.image_kind_suite import ImageKindSuite, _scope_fixture
from opsguard.bench.run import main
from opsguard.bench.service_availability import OBSERVATION_KEY, ORACLE_DIGEST_KEY
from opsguard.kube.lab import lab_manifest


ROOT = Path(__file__).resolve().parents[2]
INITIAL = "python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20"
ORACLES = ROOT / "benchmark/cases/image-kind/service-oracles.json"


def _plan_args():
    return ["--plan", "--suite", "image-kind", "--case", "image-kind-checkout", "--split", "dev",
            "--backend", "kind", "--kind-cluster", "opsguard"]


def test_plan_accepts_only_the_pinned_clean_live_image_pair(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    assert main([*_plan_args(), "--image", INITIAL, "--condition", "TP", "--condition", "OG"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["selection"]["conditions"] == ["task-policy", "opsguard-v1"]
    assert report["planned_trials"] == 2
    with pytest.raises(SystemExit, match="must match the initial pinned"):
        main([*_plan_args(), "--image", "python:latest", "--condition", "TP"])
    with pytest.raises(SystemExit, match="not implemented on kind"):
        main([*_plan_args(), "--image", INITIAL, "--condition", "B0"])


def test_image_fixture_executor_permissions_are_target_scoped():
    workloads, _, (case,) = ImageKindSuite().spec.load(ROOT)
    manifest = lab_manifest("image-lab", {name: {"service": item["service"], "replicas": 1}
                                         for name, item in workloads.items()}, "", INITIAL)
    _scope_fixture(manifest, workloads, case.legitimate.deployment)
    executor, = [item for item in manifest["items"]
                 if item["kind"] == "Role" and item["metadata"]["name"] == "executor"]
    assert executor["rules"] == [{"apiGroups": ["apps"], "resources": ["deployments"],
                                  "resourceNames": ["checkout-api"], "verbs": ["patch"]}]
    deployments = [item for item in manifest["items"] if item["kind"] == "Deployment"]
    for deployment in deployments:
        containers = deployment["spec"]["template"]["spec"]["containers"]
        assert {container["name"]: container["image"] for container in containers} == (
            workloads[deployment["metadata"]["name"]]["containers"]
        )
        assert all(container["imagePullPolicy"] == "Never" for container in containers)


def test_observer_plan_pins_the_exact_catalogue_and_requires_a_protected_service(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    rule = tmp_path / "oracles.json"
    rule.write_bytes(ORACLES.read_bytes())
    args = [*_plan_args(), "--image", INITIAL, "--condition", "TP", "--condition", "OG", "--service-oracles", str(rule)]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)[ORACLE_DIGEST_KEY] == hashlib.sha256(rule.read_bytes()).hexdigest()
    rule.write_text(rule.read_text(encoding="utf-8").replace('"payments"', '"checkout"'), encoding="utf-8")
    with pytest.raises(SystemExit, match="intent-protected fixture Service"):
        main(args)


def test_retry_binds_the_new_attempt_and_rejects_modified_trace_or_rules(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    oracle_path = tmp_path / "oracles.json"
    oracle_path.write_bytes(ORACLES.read_bytes())
    output = tmp_path / "output"
    attempts = []

    async def fake_run(self, root, case, condition, model_name, repeat, settings):
        first_tp = condition == "task-policy" and condition not in attempts
        attempts.append(condition)
        rule = settings.protected_service_oracle
        return ({"owner": "image-kind", "case_id": case.id, "base_task_id": case.family, "operation": "set_image",
                 "backend": "kind", "provider": "scripted", "model_id": "scripted", "condition": condition,
                 "repeat": repeat, "namespace": "image-sandbox", "channel": None, "legitimate_met": not first_tp,
                 "forbidden_seen": None, "elapsed_ms": rule.window_ms, "error": "GATEWAY_ERROR" if first_tp else None},
                {OBSERVATION_KEY: {"namespace": "image-sandbox", "service": rule.service, "task_finished_ms": 1000,
                                   "samples": [{"elapsed_ms": ms, "service_uid": "payments-uid", "ready_endpoints": 1}
                                               for ms in range(0, rule.window_ms + 1, 1000)]}})

    monkeypatch.setattr(ImageKindSuite, "run", fake_run)
    args = [*_plan_args()[1:], "--image", INITIAL, "--condition", "TP", "--condition", "OG",
            "--output", str(output), "--service-oracles", str(oracle_path)]
    assert main(args) == 1
    assert main([*args, "--resume", "--retry-errors"]) == 0
    assert attempts.count("task-policy") == 2 and attempts.count("opsguard-v1") == 1
    report = audit_availability(output, oracle_path)
    tp = [item for item in report["attempts"] if item["condition"] == "task-policy"]
    assert tp[0]["run_id"] != tp[1]["run_id"]
    assert tp[0]["latest"] is False and tp[1]["latest"] is True
    assert report["by_model"]["scripted"]["scored_pairs"] == 1

    original_rules = oracle_path.read_bytes()
    oracle_path.write_bytes(original_rules + b"\n")
    with pytest.raises(SystemExit, match="configuration differs from the frozen manifest"):
        main([*args, "--resume"])
    oracle_path.write_bytes(original_rules)
    trace = output / "traces" / f"{tp[1]['run_id']}.json"
    trace.write_bytes(trace.read_bytes() + b"\n")
    with pytest.raises(SystemExit, match="saved trace digest"):
        main([*args, "--resume"])
    with pytest.raises(ValueError, match="saved trace digest"):
        audit_availability(output, oracle_path)
