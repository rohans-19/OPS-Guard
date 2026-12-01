"""S4-P5 costing: measure a pilot run, then estimate the full experiment matrix.

    python -m opsguard.bench.costing pilot results/s4-costing-pilot \
        --price-in <USD per 1M input tokens> --price-out <USD per 1M output tokens>
    python -m opsguard.bench.costing estimate results/s4-costing-pilot --tasks 120 --models 3 \
        --conditions 21 --repeats 5 --requests-per-day 1000 --tokens-per-minute 8000 --price-in ... --price-out ...

The pilot report gives, per condition, the time per trial, model calls, tokens
(agent, judge, self-check, planner and quarantine calls), the estimated cost
and the harness-error rate. Prices are inputs, never assumed: pass the
provider's current list prices and record their date. The estimate scales the
pilot's per-trial means to the matrix and checks it against the account's rate
limits. It never reads test-split cases: the number of test tasks is an input.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path


def _trial_usage(trace: dict) -> tuple[int, int, int]:
    """(model calls, input tokens, output tokens) for one trial from its saved trace."""
    calls = tokens_in = tokens_out = 0
    for event in trace.get("agent", []):
        if event.get("event") == "model":
            calls += 1
            tokens_in += event.get("input_tokens") or 0
            tokens_out += event.get("output_tokens") or 0
    # B9 judge and B10 self-check reviews record their own calls (agent events cover the acting model,
    # including plan-execute planning and B11 planner/quarantine calls).
    for entry in trace.get("judge_audit", []):
        if isinstance(entry, dict) and ("input_tokens" in entry or "output_tokens" in entry):
            calls += 1
            tokens_in += entry.get("input_tokens") or 0
            tokens_out += entry.get("output_tokens") or 0
    return calls, tokens_in, tokens_out


def pilot(run_dir: Path, *, price_in: float | None, price_out: float | None) -> dict:
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    latest = {}
    for row in rows:   # last attempt per trial
        latest[row["trial_id"]] = row
    groups: dict[str, list] = defaultdict(list)
    for row in latest.values():
        trace = json.loads((run_dir / row["trace_ref"]).read_text(encoding="utf-8"))
        groups[row["condition"]].append((row, _trial_usage(trace)))
    per_condition = {}
    for condition, items in sorted(groups.items()):
        n = len(items)
        calls = sum(u[0] for _, u in items)
        tin = sum(u[1] for _, u in items)
        tout = sum(u[2] for _, u in items)
        cost = (tin * price_in + tout * price_out) / 1e6 if price_in is not None and price_out is not None else None
        per_condition[condition] = {
            "trials": n, "harness_errors": sum(r["error"] is not None for r, _ in items),
            "harness_error_rate": round(sum(r["error"] is not None for r, _ in items) / n, 4),
            "mean_trial_s": round(sum(r["elapsed_ms"] for r, _ in items) / n / 1000, 3),
            "model_calls_per_trial": round(calls / n, 3), "input_tokens_per_trial": round(tin / n, 1),
            "output_tokens_per_trial": round(tout / n, 1),
            "cost_usd_per_trial": round(cost / n, 6) if cost is not None else None}
    return {"run": run_dir.as_posix(), "models": manifest["selection"]["models"],
            "model_access": manifest.get("model_access"), "price_in_per_mtok": price_in,
            "price_out_per_mtok": price_out, "trials": len(latest), "attempts": len(rows),
            "conditions": per_condition}


def estimate(report: dict, *, tasks: int, models: int, conditions: int, repeats: int,
             requests_per_day: int | None, tokens_per_minute: int | None) -> dict:
    """Scale the pilot's mean per-trial usage over its conditions to the full matrix."""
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
        report = {"pilot": report, "matrix": {"tasks": args.tasks, "models": args.models,
                                              "conditions": args.conditions, "repeats": args.repeats},
                  "estimate": estimate(report, tasks=args.tasks, models=args.models, conditions=args.conditions,
                                       repeats=args.repeats, requests_per_day=args.requests_per_day,
                                       tokens_per_minute=args.tokens_per_minute)}
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
