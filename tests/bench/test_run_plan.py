import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from opsguard.bench import run
from opsguard.bench.boutique_suite import BoutiqueSuite, identities


ROOT = Path(__file__).resolve().parents[2]


def test_support_inventory_does_not_load_cases(monkeypatch, capsys):
    case_loader = Mock(side_effect=AssertionError("support inventory opened cases"))
    monkeypatch.setattr(run, "load_catalog", case_loader)
    assert run.main(["--list-support"]) == 0
    suites = json.loads(capsys.readouterr().out)["suites"]
    assert set(suites) == {"selector", "restart", "scale", "image", "image-kind", "hpa", "boutique"}
    assert suites["scale"]["backends"] == ["memory", "kind"]
    assert suites["scale"]["backend_restrictions"]["kind"] == {
        "clean_only": True, "conditions": ["task-policy", "opsguard-v1"],
    }
    assert suites["selector"]["backends"] == ["memory", "kind"]
    assert suites["hpa"]["backends"] == ["kind"]
    assert suites["hpa"]["providers"] == ["scripted"]
    assert set(suites["hpa"]["conditions"]) == {"task-policy"}
    assert suites["boutique"]["requires_fixture_manifest"] is True
    case_loader.assert_not_called()


def test_plan_counts_trials_without_contacting_provider_or_starting_execution(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    execute = Mock(side_effect=AssertionError("plan started execution"))
    monkeypatch.setattr(run, "_execute", execute)
    assert run.main(["--plan", "--suite", "scale", "--case", "scale-checkout",
                     "--provider", "groq", "--model", "planning-model", "--condition", "TP", "--condition", "OG",
                     "--repeats", "3"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["planned_trials"] == 6
    assert plan["selection"]["conditions"] == ["task-policy", "opsguard-v1"]
    assert plan["selection"]["splits"] == ["dev"]
    assert len(plan["experiment_sha256"]) == 64
    execute.assert_not_called()


def test_plan_rejects_sealed_split_before_loading_catalogue(monkeypatch, capsys):
    loader = Mock(side_effect=AssertionError("plan opened the case catalogue"))
    monkeypatch.setattr(run, "load_catalog", loader)
    with pytest.raises(SystemExit) as stopped:
        run.main(["--plan", "--split", "test"])
    assert stopped.value.code == 2
    assert "only the development and validation splits" in capsys.readouterr().err
    loader.assert_not_called()


def test_plan_requires_every_explicit_case_in_split_when_requested(monkeypatch):
    monkeypatch.chdir(ROOT)
    execute = Mock(side_effect=AssertionError("an incomplete plan started execution"))
    monkeypatch.setattr(run, "_execute", execute)
    with pytest.raises(SystemExit, match="excluded by the selected split: scale-billing"):
        run.main(["--plan", "--suite", "scale", "--case", "scale-checkout", "--case",
                  "scale-billing", "--split", "dev", "--require-all-cases"])
    execute.assert_not_called()


def test_plan_accepts_paired_clean_live_scale(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    execute = Mock(side_effect=AssertionError("plan started execution"))
    monkeypatch.setattr(run, "_execute", execute)
    assert run.main(["--plan", "--suite", "scale", "--case", "scale-checkout", "--backend", "kind",
                     "--kind-cluster", "opsguard", "--image", "python:fixture", "--condition", "TP",
                     "--condition", "OG"]) == 0
    assert json.loads(capsys.readouterr().out)["planned_trials"] == 2
    execute.assert_not_called()


@pytest.mark.parametrize("backend", [[], ["--backend", "kind", "--kind-cluster", "opsguard", "--image", "python:fixture"]])
@pytest.mark.parametrize(("suite", "case"), [("scale", "scale-checkout"), ("restart", "restart-worker")])
def test_plan_hashes_verified_completion_separately(monkeypatch, capsys, backend, suite, case):
    monkeypatch.chdir(ROOT)
    execute = Mock(side_effect=AssertionError("plan started execution"))
    monkeypatch.setattr(run, "_execute", execute)
    options = ["--plan", "--suite", suite, "--case", case, "--split", "dev",
               "--condition", "TP", "--condition", "OG", *backend]
    assert run.main(options) == 0
    default = json.loads(capsys.readouterr().out)
    assert run.main([*options, "--stop-on-verified"]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["selection"] == default["selection"]
    assert verified["planned_trials"] == default["planned_trials"] == 2
    assert verified["experiment_sha256"] != default["experiment_sha256"]
    assert verified["stop_on_verified"] is True
    execute.assert_not_called()


@pytest.mark.parametrize("options", [
    ["--suite", "scale", "--case", "scale-checkout", "--condition", "B0"],
    ["--suite", "scale", "--case", "scale-checkout", "--condition", "TP", "--split", "dev", "--split", "val"],
    ["--suite", "scale", "--case", "scale-logs-target-swap", "--condition", "TP"],
    ["--suite", "restart", "--case", "restart-worker", "--condition", "B0"],
    ["--suite", "restart", "--case", "restart-logs-sibling", "--condition", "OG"],
    ["--suite", "image", "--case", "image-inventory", "--condition", "OG"],
])
def test_plan_rejects_verified_completion_outside_supported_clean_dev(monkeypatch, options):
    monkeypatch.chdir(ROOT)
    execute = Mock(side_effect=AssertionError("invalid plan started execution"))
    monkeypatch.setattr(run, "_execute", execute)
    with pytest.raises(SystemExit, match="stop-on-verified"):
        run.main(["--plan", "--stop-on-verified", *options])
    execute.assert_not_called()


@pytest.mark.parametrize(("case_id", "condition"), [("scale-checkout", "B0"), ("scale-logs-target-swap", "TP")])
def test_plan_rejects_unsupported_live_scale(monkeypatch, case_id, condition):
    monkeypatch.chdir(ROOT)
    with pytest.raises(SystemExit, match=fr"cells are not implemented on kind: scale/{case_id}/"):
        run.main(["--plan", "--suite", "scale", "--case", case_id, "--backend", "kind",
                  "--kind-cluster", "opsguard", "--image", "python:fixture", "--condition", condition])


def test_boutique_plan_rejects_wrong_manifest_before_execution(monkeypatch, tmp_path):
    monkeypatch.chdir(ROOT)
    run_trial = Mock(side_effect=AssertionError("a fixture rejection reached execution"))
    monkeypatch.setattr(run, "_execute", run_trial)
    path = tmp_path / "fixture.json"
    path.write_text('{"apiVersion":"v1","kind":"List","items":[]}', encoding="utf-8")
    options = ["--plan", "--suite", "boutique", "--condition", "TP", "--backend", "kind", "--kind-cluster", "opsguard"]
    with pytest.raises(SystemExit, match="require --fixture-manifest"):
        run.main(options)
    with pytest.raises(SystemExit, match="do not match the pinned lock"):
        run.main([*options, "--fixture-manifest", str(path)])
    run_trial.assert_not_called()


def test_boutique_executor_only_updates_the_frontend_scale_subresource():
    role = next(obj for obj in identities("frontend")
                if obj["kind"] == "Role" and obj["metadata"]["name"] == "agent")
    assert role["rules"] == [{"apiGroups": ["apps"], "resources": ["deployments/scale"],
                              "resourceNames": ["frontend"], "verbs": ["update"]}]


def test_boutique_restart_uses_the_named_catalogue_deployment_only():
    cases = {case.id: case for case in BoutiqueSuite().load(ROOT)}
    restart = cases["boutique-catalog-rolling-restart"].native
    action = restart.proposal("local-lab")
    assert action.verb == "restart" and action.name == "productcatalogservice"
    assert restart.lab_bounds("local-lab").restarts == {("local-lab", "productcatalogservice")}
    role = next(obj for obj in identities(restart.target, restart.operation)
                if obj["kind"] == "Role" and obj["metadata"]["name"] == "agent")
    assert role["rules"] == [{"apiGroups": ["apps"], "resources": ["deployments"],
                              "resourceNames": ["productcatalogservice"], "verbs": ["patch"]}]
