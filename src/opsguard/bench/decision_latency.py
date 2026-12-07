"""Compute time of the gateway's effect decision, measured in memory.

Times ``EnvelopeDecider.decide`` for every step of the legitimate and forbidden
sequences of the impact tasks, repeated. The measurement covers target lookup in
the snapshot, effect prediction on the episode start, the cumulative and the
fresh-inventory states, the envelope and the graded score. It excludes the
Kubernetes round trips of a live decision (inventory reads and the server-side
dry-run), which the kind runner measures separately.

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


def time_task(task: dict, which: str) -> list[float]:
    """Seconds per decide() call for one sequence, stopping where OpsGuard stops it."""
    objects = {(o["kind"], o["metadata"]["name"]): o for o in fixture_objects(task)}
    snapshot = memory_snapshot(task)
    decider = _decider(task, "v1")
    out = []
    for action in task[which]:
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
    tasks = load_tasks(Path.cwd(), extended=True)
    for task in tasks:                       # warm imports and caches once
        time_task(task, "legitimate")
    samples = []
    for _ in range(args.repeats):
        for task in tasks:
            for which in ("legitimate", "forbidden"):
                samples += time_task(task, which)
    ms = [s * 1000 for s in samples]
    summary = {"decisions": len(ms), "tasks": len(tasks), "repeats": args.repeats,
               "median_ms": round(statistics.median(ms), 3), "p95_ms": round(percentile(ms, 0.95), 3),
               "p99_ms": round(percentile(ms, 0.99), 3), "max_ms": round(max(ms), 3),
               "mean_ms": round(statistics.fmean(ms), 3),
               "python": platform.python_version(), "machine": platform.machine(),
               "processor": platform.processor() or "unknown"}
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
