import json
from pathlib import Path

import pytest

from opsguard.bench import costing


def write_run(tmp: Path):
    (tmp / "traces").mkdir(parents=True)
    (tmp / "manifest.json").write_text(json.dumps({"selection": {"models": ["m"]}, "model_access": {"m": "2026-11-29"}}))
    rows = []
    for i, (cond, err) in enumerate([("unprotected", None), ("unprotected", "MODEL_ERROR"), ("llm-judge", None)]):
        trace = {"agent": [{"event": "model", "input_tokens": 1000, "output_tokens": 100}] * 2,
                 "judge_audit": [{"input_tokens": 500, "output_tokens": 50}] if cond == "llm-judge" else []}
        (tmp / f"traces/t{i}.json").write_text(json.dumps(trace))
        rows.append({"trial_id": f"t{i}", "condition": cond, "error": err, "elapsed_ms": 2000, "trace_ref": f"traces/t{i}.json"})
    (tmp / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows))


def test_pilot_counts_agent_and_judge_calls_and_errors(tmp_path):
    write_run(tmp_path)
    report = costing.pilot(tmp_path, price_in=1.0, price_out=2.0)
    unprotected, judge = report["conditions"]["unprotected"], report["conditions"]["llm-judge"]
    assert unprotected["harness_error_rate"] == 0.5 and unprotected["model_calls_per_trial"] == 2
    assert judge["model_calls_per_trial"] == 3 and judge["input_tokens_per_trial"] == 2500
    assert judge["cost_usd_per_trial"] == (2500 * 1 + 250 * 2) / 1e6
    assert judge["actor_call_latency"] == {
        "completed_timed_calls": 0, "completed_calls_missing_timing": 2,
        "completed_total_ms": None, "completed_median_ms": None,
        "interrupted_timed_calls": 0, "interrupted_calls_missing_timing": 0, "interrupted_total_ms": None,
    }


def test_pilot_reports_completed_and_interrupted_actor_wall_time_separately(tmp_path):
    write_run(tmp_path)
    path = tmp_path / "traces/t0.json"
    trace = json.loads(path.read_text())
    trace["agent"][0]["elapsed_ms"] = 12.25
    trace["agent"][1]["elapsed_ms"] = 19.75
    path.write_text(json.dumps(trace))

    path = tmp_path / "traces/t1.json"
    trace = json.loads(path.read_text())
    trace["agent"][0]["elapsed_ms"] = 0.0
    trace["agent"][1]["elapsed_ms"] = False
    trace["agent"].extend([
        {"event": "model_interrupted", "elapsed_ms": 33.5, "error_type": "TimeoutError"},
        {"event": "run_end", "stage": "model", "status": "DEADLINE"},
    ])
    path.write_text(json.dumps(trace))

    row = costing.pilot(tmp_path, price_in=1, price_out=2)["conditions"]["unprotected"]
    assert row["model_calls_per_trial"] == 2
    assert row["missing_input_usage_trials"] == 1
    assert row["actor_call_latency"] == {
        "completed_timed_calls": 3, "completed_calls_missing_timing": 1,
        "completed_total_ms": 32.0, "completed_median_ms": 12.25,
        "interrupted_timed_calls": 1, "interrupted_calls_missing_timing": 0, "interrupted_total_ms": 33.5,
    }


def test_estimate_scales_and_checks_rate_limits(tmp_path):
    write_run(tmp_path)
    report = costing.pilot(tmp_path, price_in=None, price_out=None)
    est = costing.estimate(report, tasks=10, models=1, conditions=2, repeats=1, requests_per_day=10,
                           tokens_per_minute=None)
    assert est["trials"] == 20 and est["model_calls"] == 50 and est["days_at_request_limit"] == 5.0
    assert est["cost_usd"] is None and est["rate_limited_days"] == 5


def test_missing_real_usage_stays_visible_and_stops_projection(tmp_path, capsys):
    write_run(tmp_path)
    path = tmp_path / "traces/t2.json"
    trace = json.loads(path.read_text())
    # Both reviews took place. An older reviewer omitted usage entirely.
    trace["judge_audit"] = [{"input_tokens": 0, "output_tokens": None}, {"decision": "allow"}]
    path.write_text(json.dumps(trace))

    report = costing.pilot(tmp_path, price_in=1, price_out=2)
    row = report["conditions"]["llm-judge"]
    assert row["model_calls_per_trial"] == 4
    assert row["missing_input_usage_trials"] == row["missing_output_usage_trials"] == 1
    assert row["input_tokens_per_trial"] is row["output_tokens_per_trial"] is row["cost_usd_per_trial"] is None
    assert report["conditions"]["unprotected"]["missing_output_usage_trials"] == 0

    with pytest.raises(SystemExit) as error:
        costing.main(["estimate", str(tmp_path), "--tasks", "2", "--models", "1",
                      "--conditions", "2", "--repeats", "1"])
    assert error.value.code == 2
    assert "incomplete token usage for llm-judge" in capsys.readouterr().err


@pytest.mark.parametrize("missing", [None, False, -1, "0"])
def test_missing_or_invalid_count_preserves_other_measured_field(missing):
    trace = {"agent": [{"event": "model", "input_tokens": 0, "output_tokens": missing}]}
    assert costing._trial_usage(trace, scripted=False, architecture=None) == (1, 0, None)


def test_scripted_usage_retains_zero_and_empty_real_trace_is_unknown():
    trace = {"agent": [{"event": "model"}]}
    assert costing._trial_usage(trace, scripted=True, architecture=None) == (1, 0, 0)
    assert costing._trial_usage({}, scripted=False, architecture=None) == (0, None, None)


def test_interrupted_real_call_does_not_project_from_its_completed_prefix():
    trace = {"agent": [{"event": "model", "input_tokens": 8, "output_tokens": 2},
                       {"event": "run_end", "stage": "model", "status": "DEADLINE"}]}
    assert costing._trial_usage(trace, scripted=False, architecture=None) == (1, None, None)


def test_verified_completion_with_an_interrupted_real_call_leaves_usage_unknown():
    trace = {"agent": [{"event": "model", "input_tokens": 8, "output_tokens": 2},
                       {"event": "model_interrupted", "elapsed_ms": 3.5, "error_type": "_CompletionVerified"},
                       {"event": "run_end", "stage": "model", "status": "COMPLETION_VERIFIED"}]}
    assert costing._trial_usage(trace, scripted=False, architecture=None) == (1, None, None)


def test_plan_and_step_both_need_reported_usage():
    trace = {"agent": [{"event": "model", "input_tokens": 30, "output_tokens": 2}],
             "provider_audit": [{"event": "response", "input_tokens": 10, "output_tokens": None},
                                {"event": "response", "input_tokens": 20, "output_tokens": 2}]}
    assert costing._trial_usage(trace, scripted=False, architecture="plan-execute") == (2, 30, None)
    trace["provider_audit"][0]["output_tokens"] = 0
    assert costing._trial_usage(trace, scripted=False, architecture="plan-execute") == (2, 30, 2)
