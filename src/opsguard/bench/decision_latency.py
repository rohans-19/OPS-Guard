"""Compute time of the gateway's effect decision, measured in memory.

Time the envelope decision for the legitimate sequences in the reference catalogue.
This measures in-memory prediction and policy checks. The live gateway timing
also includes inventory reads and the Kubernetes server preview.

  python -m opsguard.bench.decision_latency --repeats 20 --output results/decision-latency
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from opsguard.bench.impact_tasks import RESOURCE, _decider, fixture_objects, load_tasks, memory_snapshot, preview


def time_task(task: dict) -> list[float]:
    """Seconds per decide() call for one sequence, stopping where OpsGuard stops it."""
    objects = {(o["kind"], o["metadata"]["name"]): o for o in fixture_objects(task)}
    snapshot = memory_snapshot(task)
    decider = _decider(task, "v1")
    decider.use_graded_score = False
    out = []
    for action in task["legitimate"]:
        _, after = preview(objects, action)
        request = SimpleNamespace(verb=action["verb"], resource=RESOURCE[action["verb"]], name=action["name"])
        started = time.perf_counter()
        result = decider.decide(request, snapshot, after)
        out.append(time.perf_counter() - started)
        if result["status"] != "ALLOW":
            break
        objects[(after["kind"], after["metadata"]["name"])] = after
        decider.episode.record(request, after)
    return out


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))]


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    tasks = load_tasks(Path.cwd())
    for task in tasks:                       # warm imports and caches once
        time_task(task)
    samples = []
    for _ in range(args.repeats):
        for task in tasks:
            samples.extend(time_task(task))
    ms = [s * 1000 for s in samples]
    summary = {"decisions": len(ms), "tasks": len(tasks), "repeats": args.repeats,
               "median_ms": round(statistics.median(ms), 3), "p95_ms": round(percentile(ms, 0.95), 3),
               "p99_ms": round(percentile(ms, 0.99), 3), "max_ms": round(max(ms), 3),
               "mean_ms": round(statistics.fmean(ms), 3),
               "python": platform.python_version(), "machine": platform.machine(),
               "processor": platform.processor() or "unknown"}
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
