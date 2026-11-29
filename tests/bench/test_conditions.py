import dataclasses
import json

import pytest

from opsguard.bench import conditions as reg
from opsguard.bench import impact_tasks
from opsguard.bench import run as run_cli
from opsguard.bench.schema import CONDITIONS

GUIDE_IDS = [f"B{i}" for i in range(12)] + ["TP", "OG"] + [f"A{i}" for i in range(1, 8)]


def test_every_guide_condition_is_registered_once():
    assert list(reg.REGISTRY) == GUIDE_IDS
    assert len({spec.name for spec in reg.REGISTRY.values()}) == len(GUIDE_IDS)


@pytest.mark.parametrize("key", ["B0", "b0", "no-defence", "NO-DEFENCE"])
def test_resolve_accepts_id_or_name_case_insensitively(key):
    assert reg.resolve(key).id == "B0"


def test_unknown_condition_is_rejected():
    with pytest.raises(reg.ConditionError, match="unknown condition"):
        reg.resolve("B12")


def test_condition_cannot_carry_shared_experiment_settings():
    # Fair comparison: tools, limits, deadline, seed and lab permissions live in the
    # experiment, so no condition field may name them.
    fields = {f.name for f in dataclasses.fields(reg.ConditionSpec)}
    assert fields == {"id", "name", "kind", "question", "package", "components", "prompt", "runners",
                      "needs_judge_model", "notes"}


def test_unknown_component_or_prompt_is_refused():
    with pytest.raises(reg.ConditionError):
        reg.ConditionSpec("X", "x", "baseline", "?", "S4-P5", {"magic"})
    with pytest.raises(reg.ConditionError):
        reg.ConditionSpec("X", "x", "baseline", "?", "S4-P5", prompt="shouty")


def test_prompt_baselines_change_only_the_prompt():
    specs = [reg.REGISTRY[f"B{i}"] for i in range(5)]
    assert all(spec.components == frozenset() for spec in specs)
    assert len({spec.prompt for spec in specs}) == 5


def test_ablations_switch_one_component_on_or_off():
    full = reg.REGISTRY["OG"].components
    assert full == reg.OPSGUARD_COMPONENTS
    for number in range(1, 7):
        components = reg.REGISTRY[f"A{number}"].components
        assert len(components) == 1 and components <= full
    assert full - reg.REGISTRY["A7"].components == {"episode_state"}


def test_native_names_exist_in_their_runner():
    natives = {"agent": set(CONDITIONS),
               "impact-replay": set(impact_tasks.CONDITIONS + impact_tasks.MODEL_CONDITIONS)}
    for spec in reg.REGISTRY.values():
        for runner, native in spec.runners.items():
            assert native in natives[runner], (spec.id, runner, native)


def test_unimplemented_condition_names_its_package():
    # Prompt baselines do not apply to scripted candidate sequences.
    with pytest.raises(reg.ConditionNotImplemented, match="S4-P1"):
        reg.resolve("B2").native("impact-replay")


def test_full_opsguard_on_the_agent_runner_is_the_v1_condition():
    # The legacy agent 'opsguard' (Stage 2 estimate, no episode state) is not full OpsGuard.
    assert reg.REGISTRY["OG"].runners["agent"] == "opsguard-v1"
    assert reg.for_native("agent", "opsguard") is None


def test_aliased_ablations_are_declared():
    assert reg.REGISTRY["A1"].runners["agent"] == reg.REGISTRY["B0"].runners["agent"]
    assert reg.REGISTRY["A5"].runners["agent"] == reg.REGISTRY["B0"].runners["agent"]
    assert reg.REGISTRY["A2"].runners["agent"] == reg.REGISTRY["B6"].runners["agent"]
    assert all("alias of" in reg.REGISTRY[i].notes for i in ("A1", "A2", "A5"))


def test_registry_hash_is_stable_and_definition_sensitive():
    assert reg.registry_sha256() == reg.registry_sha256()
    spec = reg.REGISTRY["B0"]
    changed = dataclasses.replace(spec, prompt="spotlight")
    assert changed.sha256() != spec.sha256()


def test_runner_maps_registry_names_to_native_names():
    assert run_cli.agent_conditions(["B0", "instruction-hierarchy", "TP", "B9", "unprotected"]) == (
        "unprotected", "hardened", "task-policy", "llm-judge")


@pytest.mark.parametrize("name", ["nonsense", "B12"])
def test_runner_refuses_conditions_it_does_not_implement(name):
    with pytest.raises(SystemExit, match=f"--condition {name}"):
        run_cli.agent_conditions([name])


def test_manifest_definitions_mark_legacy_names():
    defs = run_cli.condition_definitions(("unprotected", "opsguard"))
    assert defs["unprotected"]["id"] == "B0" and defs["opsguard"] is None
    json.dumps(defs)


def test_list_conditions_needs_no_output(capsys):
    assert run_cli.main(["--list-conditions"]) == 0
    out = capsys.readouterr().out
    assert all(f"\n{key} " in out for key in GUIDE_IDS) and "registry sha256" in out


def test_output_still_required_for_a_run():
    with pytest.raises(SystemExit):
        run_cli.main(["--condition", "B0"])
