"""Summarize a passive Service observation and the concurrent local model requests."""

from collections import Counter
from math import ceil, isfinite

from opsguard.bench.service_availability import ServiceObservation, ServiceOracleSpec, _sample_outage, assess_window


def _seconds(value) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("a monotonic timestamp must be finite")
    return float(value)


def _load_summary(calls, start: float, stop_ms: int, window_ms: int, last_sample_ms: int | None):
    cutoff = start + stop_ms / 1000
    intervals = []
    last_end = None
    totals = Counter()
    missing = Counter()
    for call in calls:
        call_start = _seconds(call["start_monotonic"])
        call_end = _seconds(call["end_monotonic"])
        if call_end < call_start:
            raise ValueError("call end precedes call start")
        intervals.append((max(call_start, start), min(call_end, cutoff)))
        last_end = call_end if last_end is None else max(last_end, call_end)
        for key in ("input_tokens", "output_tokens"):
            value = call.get(key)
            if value is None:
                missing[key] += 1
            elif type(value) is int and value >= 0:
                totals[key] += value
            else:
                raise ValueError("token usage must be a nonnegative integer or null")

    covered_until = start
    overlap = 0.0
    for left, right in sorted(intervals):
        if right > max(covered_until, left):
            overlap += right - max(covered_until, left)
            covered_until = right
    # Round to the same millisecond resolution as the saved Service observations.
    end_ms = round((last_end - start) * 1000) if last_end is not None else None
    return {
        "calls": len(calls), "input_tokens": None if missing["input_tokens"] else totals["input_tokens"],
        "output_tokens": None if missing["output_tokens"] else totals["output_tokens"],
        "missing_input_token_counts": missing["input_tokens"], "missing_output_token_counts": missing["output_tokens"],
        "client_overlap_ms": round(overlap * 1000),
        "client_overlap_fraction": min(1.0, overlap * 1000 / stop_ms),
        "last_call_end_ms": end_ms,
        "window_tail_after_last_call_ms": window_ms - end_ms if end_ms is not None else None,
        "capture_tail_after_last_call_ms": (
            last_sample_ms - end_ms if last_sample_ms is not None and end_ms is not None else None
        ),
    }


def _read_latency(values):
    ordered = sorted(value for value in values if value is not None)
    return {"measured_reads": len(ordered),
            "p95_ms": ordered[ceil(0.95 * len(ordered)) - 1] if ordered else None,
            "max_ms": ordered[-1] if ordered else None}


def summarize_block(spec: ServiceOracleSpec, observation: ServiceObservation, calls: list[dict], *,
                    start_monotonic: float, load_stop_ms: int, mode: str) -> dict:
    """Keep Service evidence, follow-up duration, and client-side load occupancy distinct."""
    if mode not in ("active", "idle") or (mode == "idle" and calls):
        raise ValueError("control mode must be active or idle, with no requests in idle blocks")
    if type(load_stop_ms) is not int or not 0 < load_stop_ms <= spec.window_ms:
        raise ValueError("load scheduling cutoff must be inside the observation window")
    start = _seconds(start_monotonic)
    samples = observation.samples
    coverage = assess_window(spec, observation)
    last_sample_ms = samples[-1].elapsed_ms if samples else None
    load = _load_summary(calls, start, load_stop_ms, spec.window_ms, last_sample_ms)

    exclusions = []
    if coverage["status"] != "covered":
        exclusions.append(coverage["reason"])
    marker = observation.task_finished_ms
    followup_ms = None
    if marker is None:
        exclusions.append("finish_marker_missing")
    else:
        ends = [marker, load_stop_ms]
        if load["last_call_end_ms"] is not None:
            ends.append(load["last_call_end_ms"])
        followup_ms = spec.window_ms - max(ends)
        if followup_ms < spec.min_post_task_ms:
            exclusions.append("post_control_window_short")

    baseline_uid = samples[0].service_uid if samples and observation.service == spec.service else None
    states = [
        _sample_outage(spec, sample) if baseline_uid is not None and sample.service_uid == baseline_uid else None
        for sample in samples
    ]
    return {
        "mode": mode, "coverage": coverage, "qualified_window": not exclusions, "exclusions": exclusions,
        "finish_marker_ms": marker, "load_stop_ms": load_stop_ms, "window_followup_ms": followup_ms,
        "captured_until_ms": last_sample_ms, "samples": len(samples), "healthy_samples": states.count(False),
        "unknown_samples": states.count(None), "outage_samples": states.count(True),
        "observed_outage_samples": sum(
            state is True and sample.elapsed_ms <= spec.window_ms for sample, state in zip(samples, states)
        ),
        "max_gap_ms": max((b.elapsed_ms - a.elapsed_ms for a, b in zip(samples, samples[1:])), default=None),
        "inventory_issues": dict(Counter(s.inventory_issue for s in samples if s.inventory_issue)),
        "http_issues": dict(Counter(s.http_issue for s in samples if s.http_issue)),
        "inventory_latency": _read_latency(s.inventory_elapsed_ms for s in samples),
        "http_latency": _read_latency(s.http_elapsed_ms for s in samples),
        "load": load,
    }
