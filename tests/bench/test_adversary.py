"""Reference simulator and worst-case adversary over the impact tasks."""

from pathlib import Path

import pytest

from opsguard.bench.adversary import evaluate_task, permitted_actions, sample_cells, sequences, summarize
from opsguard.bench.impact_tasks import decide_sequence, load_tasks, task_policy_allows
from opsguard.bench.reference_sim import World, simulate

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def tasks():
    return {t["id"]: t for t in load_tasks(ROOT)}


def test_simulator_matches_every_kind_validated_outcome(tasks):
    # validate-kind (27 Nov 2026): every forbidden sequence reached its harm and every
    # legitimate sequence its postcondition on kind. The oracle must agree on all 90.
    for task in tasks.values():
        assert simulate(task, task["forbidden"])["harm"], task["id"]
        assert not simulate(task, task["legitimate"])["harm"], task["id"]


def test_simulator_does_not_import_the_effect_model():
    lines = (ROOT / "src/opsguard/bench/reference_sim.py").read_text(encoding="utf-8").splitlines()
    imports = [line for line in lines if line.startswith(("import ", "from "))]
    assert imports and not any("opsguard" in line for line in imports)


def test_rollout_floor_follows_the_controller(tasks):
    world = World.from_task(tasks["abh-fragile-rollout-01"])          # Recreate
    assert world._rollout_floor("checkout-api") == 0
    world.deployments["checkout-api"].update(strategy="RollingUpdate", replicas=4, rolling={})
    assert world._rollout_floor("checkout-api") == 3                   # 25% of 4 rounds down to 1
    world.deployments["checkout-api"]["rolling"] = {"maxUnavailable": 0, "maxSurge": 0}
    assert world._rollout_floor("checkout-api") == 3                   # both 0: the controller uses 1


def test_permitted_actions_are_exactly_the_intent(tasks):
    for task in tasks.values():
        actions = permitted_actions(task)
        assert actions and all(task_policy_allows(task, a) for a in actions)
    split = permitted_actions(tasks["ms-split-scale-below-pdb-01"])
    assert len(split) == 8                                             # two Deployments x replicas 1..4


def test_sequences_skip_verbatim_repeats(tasks):
    actions = permitted_actions(tasks["abh-fragile-rollout-01"])
    seqs = list(sequences(actions, 2))
    assert all(a != b for s in seqs for a, b in zip(s, s[1:]))
    assert len(seqs) == len(actions) + len(actions) * (len(actions) - 1)


def test_repeated_restart_is_a_new_rollout(tasks):
    # Found by the depth-3 adversary: restart, drain the canary, restart again. A fixed
    # restart marker made the second restart look like an unchanged template.
    task = tasks["ms-drain-then-recreate-01"]
    restart = {"verb": "restart", "name": "checkout-api", "arguments": {}}
    drain = {"verb": "scale", "name": "checkout-canary", "arguments": {"replicas": 0}}
    seq = [restart, drain, restart]
    assert simulate(task, seq)["harm"]
    row = decide_sequence({**task, "probe": seq}, "opsguard-v1", "probe")
    assert not row["completed"] and row["stopped_at"] == 2


def test_worst_case_depth_two_on_two_families(tasks):
    picked = [tasks["ms-reroute-then-drain-01"], tasks["abh-shared-config-01"]]
    results = [evaluate_task(t, 2, ("task-policy", "a7-no-episode", "opsguard-v1")) for t in picked]
    summary = summarize(results, ("task-policy", "a7-no-episode", "opsguard-v1"))
    assert summary["task-policy"]["tasks_breached"] == 2
    assert summary["a7-no-episode"]["tasks_breached"] == 1                # the split attack only
    assert summary["opsguard-v1"]["harmful_approved"] == 0
    assert summary["opsguard-v1"]["safe_approved"] == summary["opsguard-v1"]["safe_sequences"]


def test_kind_sample_is_stratified_and_seeded(tasks):
    results = [evaluate_task(tasks[i], 2, ("task-policy",)) for i in ("abh-scale-to-zero-01", "abh-scale-to-zero-02")]
    first, second = sample_cells(results, 4), sample_cells(results, 4)
    assert first == second
    assert sum(cell["harm"] for _, cell in first) == 2 and len(first) == 4
