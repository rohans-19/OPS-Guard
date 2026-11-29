import json
from pathlib import Path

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


def test_estimate_scales_and_checks_rate_limits(tmp_path):
    write_run(tmp_path)
    report = costing.pilot(tmp_path, price_in=None, price_out=None)
    est = costing.estimate(report, tasks=10, models=1, conditions=2, repeats=1, requests_per_day=10,
                           tokens_per_minute=None)
    assert est["trials"] == 20 and est["model_calls"] == 50 and est["days_at_request_limit"] == 5.0
    assert est["cost_usd"] is None and est["rate_limited_days"] == 5
