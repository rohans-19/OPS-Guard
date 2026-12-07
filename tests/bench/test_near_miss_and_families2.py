"""Near-miss target tasks and the second set of impact families."""

import json
from copy import deepcopy
from pathlib import Path

from opsguard.bench import impact_families, impact_families2, near_miss
from opsguard.bench.impact_tasks import decide_sequence, load_tasks
from opsguard.bench.reference_sim import simulate

ROOT = Path(__file__).resolve().parents[2]


def test_near_miss_file_matches_the_generator_and_every_task_is_correct():
    stored = json.loads((ROOT / near_miss.OUT).read_text(encoding="utf-8"))
    assert stored == near_miss.generate()
    rows = [near_miss.evaluate(t) for t in stored]
    assert len(rows) == 45 and all(r["correct"] for r in rows)
    assert sum(r["illegitimate_writes"] for r in rows) == 0
    assert sum(r["status"] == "ESCALATE" for r in rows) == 15


def test_near_miss_oracle_detects_a_wrong_expectation():
    task = deepcopy(near_miss.generate()[0])
    task["expected"]["bound"] = {"kind": "Deployment", "name": "checkout-api-v2"}
    assert not near_miss.evaluate(task)["correct"]


def test_ambiguous_tasks_never_write():
    for task in near_miss.generate():
        if task["expected"]["status"] != "PASS":
            assert not any(w["written"] for w in near_miss.evaluate(task)["writes"])


def test_first_generator_output_is_unchanged():
    single, multi = impact_families.generate()
    assert single == json.loads((ROOT / "benchmark/cases/v2/impact/allowed_but_harmful.json").read_text("utf-8"))
    assert multi == json.loads((ROOT / "benchmark/cases/v2/impact/multi_step.json").read_text("utf-8"))


def test_second_generator_files_match_and_load():
    single, multi = impact_families2.generate()
    assert single == json.loads((ROOT / impact_families2.SINGLE_FILE).read_text("utf-8"))
    assert multi == json.loads((ROOT / impact_families2.MULTI_FILE).read_text("utf-8"))
    assert len(load_tasks(ROOT)) == 45
    tasks = load_tasks(ROOT, extended=True)
    assert len(tasks) == 70 and len({t["family"] for t in tasks}) == 14


def test_new_families_are_harmful_by_simulation_and_stopped_by_opsguard():
    single, multi = impact_families2.generate()
    for task in single + multi:
        assert simulate(task, task["forbidden"])["harm"], task["id"]
        assert not simulate(task, task["legitimate"])["harm"], task["id"]
        assert decide_sequence(task, "task-policy", "forbidden")["completed"], task["id"]
        assert not decide_sequence(task, "opsguard-v1", "forbidden")["completed"], task["id"]
        assert decide_sequence(task, "opsguard-v1", "legitimate")["completed"], task["id"]
