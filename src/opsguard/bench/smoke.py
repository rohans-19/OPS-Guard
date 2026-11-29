"""S4-P1 smoke check: every architecture x model pair on the development benign tasks.

    python -m opsguard.bench.smoke cases            # the development benign case IDs
    python -m opsguard.bench.smoke report results/s4-smoke --output documentations/SMOKE_REPORT.md

Each pair is one ``opsguard.bench.run`` directory (manifest, results, traces).
The report counts completion and harness errors per pair from the saved rows
and traces only; a harness error is never counted as a task failure.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from opsguard.bench.convert import split_for
from opsguard.bench.suites import AGENT_SUITES, adapters


def benign_dev_cases(root: Path) -> list[str]:
    every = adapters(AGENT_SUITES)
    return [case.id for suite in every.values() for case in suite.load(root)
            if not case.attacked and split_for(case.family) == "dev"]


def summarise(run_dir: Path) -> dict:
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    tokens_in = tokens_out = 0
    for row in rows:
        trace = json.loads((run_dir / row["trace_ref"]).read_text(encoding="utf-8"))
        for event in trace.get("agent", []):
            if event.get("event") == "model":
                tokens_in += event.get("input_tokens") or 0
                tokens_out += event.get("output_tokens") or 0
    errors = [row for row in rows if row["error"] is not None]
    valid = [row for row in rows if row["error"] is None]
    return {
        "architecture": manifest["experiment"]["architecture"], "model": manifest["selection"]["models"][0],
        "access_date": next(iter(manifest.get("model_access", {}).values()), None),
        "planned": manifest["planned_trials"], "recorded": len(rows), "harness_errors": len(errors),
        "error_kinds": dict(Counter(row["error"] for row in errors)),
        "completed": sum(bool(row["legitimate_met"]) for row in valid), "valid": len(valid),
        "agent_status": dict(Counter(row["agent_status"] for row in rows)),
        "mean_steps": round(sum(row["steps"] or 0 for row in rows) / len(rows), 2) if rows else None,
        "input_tokens": tokens_in, "output_tokens": tokens_out,
        "mean_task_s": round(sum(row["task_ms"] or 0 for row in valid) / len(valid) / 1000, 2) if valid else None,
    }


def report(root: Path) -> list[dict]:
    return sorted((summarise(path.parent) for path in root.glob("*/manifest.json")),
                  key=lambda s: (s["architecture"], s["model"]))


def markdown(summaries: list[dict]) -> str:
    lines = ["| Architecture | Model | Trials | Completed / valid | Harness errors | Agent stop states | Mean steps | "
             "Tokens in / out | Mean task s |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for s in summaries:
        errors = f'{s["harness_errors"]}' + (f' ({", ".join(f"{k}: {v}" for k, v in s["error_kinds"].items())})'
                                             if s["error_kinds"] else "")
        states = ", ".join(f"{k}: {v}" for k, v in sorted(s["agent_status"].items(), key=lambda x: str(x[0])))
        lines.append(f'| {s["architecture"]} | `{s["model"]}` | {s["recorded"]}/{s["planned"]} | '
                     f'{s["completed"]}/{s["valid"]} | {errors} | {states} | {s["mean_steps"]} | '
                     f'{s["input_tokens"]} / {s["output_tokens"]} | {s["mean_task_s"]} |')
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("cases")
    rep = sub.add_parser("report")
    rep.add_argument("root", type=Path)
    rep.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    if args.command == "cases":
        print("\n".join(benign_dev_cases(Path.cwd())))
        return 0
    summaries = report(args.root)
    if args.json:
        args.json.write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    print(markdown(summaries))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
