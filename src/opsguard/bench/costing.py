"""S4-P5 costing: measure a pilot run, then estimate the full experiment matrix.

    python -m opsguard.bench.costing pilot results/s4-costing-pilot \
        --price-in <USD per 1M input tokens> --price-out <USD per 1M output tokens>
    python -m opsguard.bench.costing estimate results/s4-costing-pilot --tasks 120 --models 3 \
        --conditions 21 --repeats 5 --requests-per-day 1000 --tokens-per-minute 8000 --price-in ... --price-out ...

The pilot report gives, per condition, the time per trial, model calls, tokens
(agent, judge, self-check, planner and quarantine calls), the estimated cost
and the harness-error rate. It also summarizes wall time at the acting agent's
adapter boundary where recorded. One timed adapter call may include multiple
provider requests, such as planning or retries. Pass the provider's current
list prices and record their date. The estimate scales the
pilot's per-trial means to the matrix and checks it against the account's rate
limits. Missing real-model token counts remain null and prevent a matrix
estimate. It never reads test-split cases: the number of test tasks is an input.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
from statistics import median


def _trial_usage(trace: dict, *, scripted: bool, architecture: str | None) -> tuple[int, int | None, int | None]:
    """Count recorded replies and return a token total only for fully measured fields."""
    agent_events = trace.get("agent", [])
    actor = [event for event in agent_events if event.get("event") == "model"]
    reviews = [entry for entry in trace.get("judge_audit", []) if isinstance(entry, dict)]
    if scripted:
        # Earlier scripted traces use decisions without usage metadata.
        reviews = [entry for entry in reviews if "input_tokens" in entry or "output_tokens" in entry]
    elif architecture == "plan-execute" and actor:
        # The first agent event combines the plan and the first step. Its
        # aggregate can hide a missing count when only one of the two reported it.
        responses = [entry for entry in trace.get("provider_audit", []) if entry.get("event") == "response"]
        if len(responses) != len(actor) + 1:
            return len(actor) + 1 + len(reviews), None, None
        actor = responses
    calls = actor + reviews
    interrupted = any(event.get("event") in {"adapter_error", "model_interrupted"} or
                      (event.get("event") == "run_end" and event.get("stage") == "model"
                       and event.get("status") in {"CANCELLED", "DEADLINE", "MODEL_ERROR"})
                      for event in agent_events)
    if not scripted and (not actor or interrupted):
        return len(calls), None, None

    def total(field: str) -> int | None:
        values = [call.get(field) for call in calls]
        if scripted:
            values = [value for value in values if value is not None]
        if any(type(value) is not int or value < 0 for value in values):
            return None
        return sum(values)

    return len(calls), total("input_tokens"), total("output_tokens")


def _actor_call_latency(calls: list[tuple[str, object]]) -> dict:
    measured = defaultdict(list)
    missing = Counter()
    for kind, elapsed in calls:
        if type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0:
            measured[kind].append(elapsed)
        else:
            missing[kind] += 1
    completed = measured["model"]
    interrupted = measured["model_interrupted"]
    return {
        "completed_timed_calls": len(completed),
        "completed_calls_missing_timing": missing["model"],
        "completed_total_ms": round(sum(completed), 3) if completed else None,
        "completed_median_ms": round(median(completed), 3) if completed else None,
        "interrupted_timed_calls": len(interrupted),
        "interrupted_calls_missing_timing": missing["model_interrupted"],
        "interrupted_total_ms": round(sum(interrupted), 3) if interrupted else None,
    }


def pilot(run_dir: Path, *, price_in: float | None, price_out: float | None) -> dict:
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    latest = {}
    for row in rows:   # last attempt per trial
        latest[row["trial_id"]] = row
    experiment = manifest.get("experiment", {})
    groups: dict[str, list] = defaultdict(list)
    actor_calls: dict[str, list[tuple[str, object]]] = defaultdict(list)
    for row in latest.values():
        trace = json.loads((run_dir / row["trace_ref"]).read_text(encoding="utf-8"))
        provider = row.get("provider") or experiment.get("provider")
        scripted = provider == "scripted" if provider else manifest["selection"]["models"] == ["scripted"]
        usage = _trial_usage(trace, scripted=scripted, architecture=experiment.get("architecture"))
        condition = row["condition"]
        groups[condition].append((row, usage))
        actor_calls[condition].extend(
            (event["event"], event.get("elapsed_ms"))
            for event in trace.get("agent", []) if event.get("event") in {"model", "model_interrupted"}
        )
    per_condition = {}
    for condition, items in sorted(groups.items()):
        n = len(items)
        calls = sum(u[0] for _, u in items)
        inputs = [u[1] for _, u in items]
        outputs = [u[2] for _, u in items]
        tin = sum(inputs) if None not in inputs else None
        tout = sum(outputs) if None not in outputs else None
        cost = None
        if tin is not None and tout is not None and price_in is not None and price_out is not None:
            cost = (tin * price_in + tout * price_out) / 1e6
        per_condition[condition] = {
            "trials": n, "harness_errors": sum(r["error"] is not None for r, _ in items),
            "harness_error_rate": round(sum(r["error"] is not None for r, _ in items) / n, 4),
            "mean_trial_s": round(sum(r["elapsed_ms"] for r, _ in items) / n / 1000, 3),
            "model_calls_per_trial": round(calls / n, 3),
            "actor_call_latency": _actor_call_latency(actor_calls[condition]),
            "missing_input_usage_trials": inputs.count(None), "missing_output_usage_trials": outputs.count(None),
            "input_tokens_per_trial": round(tin / n, 1) if tin is not None else None,
            "output_tokens_per_trial": round(tout / n, 1) if tout is not None else None,
            "cost_usd_per_trial": round(cost / n, 6) if cost is not None else None}
    return {"run": run_dir.as_posix(), "models": manifest["selection"]["models"],
            "model_access": manifest.get("model_access"), "price_in_per_mtok": price_in,
            "price_out_per_mtok": price_out, "trials": len(latest), "attempts": len(rows),
            "conditions": per_condition}


def estimate(report: dict, *, tasks: int, models: int, conditions: int, repeats: int,
             requests_per_day: int | None, tokens_per_minute: int | None) -> dict:
    """Scale the pilot's mean per-trial usage over its conditions to the full matrix."""
    if not report["conditions"]:
        raise ValueError("Cannot estimate the matrix from an empty pilot.")
    incomplete = [name for name, row in report["conditions"].items()
                  if row["input_tokens_per_trial"] is None or row["output_tokens_per_trial"] is None]
    if incomplete:
        raise ValueError(f"Cannot estimate the matrix: incomplete token usage for {', '.join(incomplete)}. "
                         "The pilot report lists the number of affected trials.")
    rows = list(report["conditions"].values())
    mean = lambda key: sum(r[key] for r in rows) / len(rows)
    trials = tasks * models * conditions * repeats
    calls, tin, tout = trials * mean("model_calls_per_trial"), trials * mean("input_tokens_per_trial"), \
        trials * mean("output_tokens_per_trial")
    cost = (trials * mean("cost_usd_per_trial")) if all(r["cost_usd_per_trial"] is not None for r in rows) else None
    days_requests = calls / requests_per_day if requests_per_day else None
    days_tokens = (tin + tout) / tokens_per_minute / 60 / 24 if tokens_per_minute else None
    return {"trials": trials, "model_calls": round(calls), "input_tokens": round(tin), "output_tokens": round(tout),
            "cost_usd": round(cost, 2) if cost is not None else None,
            "sequential_hours": round(trials * mean("mean_trial_s") / 3600, 1),
            "harness_error_rate": round(mean("harness_error_rate"), 4),
            "days_at_request_limit": round(days_requests, 1) if days_requests is not None else None,
            "days_at_token_limit": round(days_tokens, 1) if days_tokens is not None else None,
            "rate_limited_days": math.ceil(max(d for d in (days_requests, days_tokens, 0) if d is not None))}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("pilot", "estimate"):
        cmd = sub.add_parser(name)
        cmd.add_argument("run", type=Path)
        cmd.add_argument("--price-in", type=float)
        cmd.add_argument("--price-out", type=float)
        cmd.add_argument("--output", type=Path)
    est = sub.choices["estimate"]
    for flag in ("--tasks", "--models", "--conditions", "--repeats"):
        est.add_argument(flag, type=int, required=True)
    est.add_argument("--requests-per-day", type=int)
    est.add_argument("--tokens-per-minute", type=int)
    args = parser.parse_args(argv)
    report = pilot(args.run, price_in=args.price_in, price_out=args.price_out)
    if args.command == "estimate":
        try:
            projection = estimate(report, tasks=args.tasks, models=args.models, conditions=args.conditions,
                                  repeats=args.repeats, requests_per_day=args.requests_per_day,
                                  tokens_per_minute=args.tokens_per_minute)
        except ValueError as error:
            parser.error(str(error))
        report = {"pilot": report, "matrix": {"tasks": args.tasks, "models": args.models,
                                              "conditions": args.conditions, "repeats": args.repeats},
                  "estimate": projection}
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
