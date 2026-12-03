import json
from pathlib import Path

import pytest

from opsguard.bench.image_kind_suite import ImageKindSuite, _scope_fixture
from opsguard.bench.run import main
from opsguard.kube.lab import lab_manifest


ROOT = Path(__file__).resolve().parents[2]
INITIAL = "python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20"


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
