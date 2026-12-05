"""Measure the clean Payments observer with and without local inference on one kind fixture."""

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
from time import monotonic
from uuid import uuid4

import httpx

from opsguard.bench.endpoint_window import EndpointWindow
from opsguard.bench.observer_control_report import summarize_block
from opsguard.bench.observer_load import (
    CHECKOUT_OUTPUT_LIMIT, CHECKOUT_ROWS, DIGEST, LOAD_PROMPT, MODEL, OUTPUT_LIMIT, exercise_model, warm_model,
)
from opsguard.bench.service_availability import OracleCatalogue, ServiceObservation
from opsguard.benchmark.kind_scale_lab import open_kind_scale_lab
from opsguard.benchmark.scale_cases import load_scale_suite


ORDER = ("idle", "active", "active", "idle")
LOAD_STOP_MS = 75_000
WASHOUT_SECONDS = 10
IMAGE = "python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20"
RULE = "benchmark/metadata/checkout-ollama-availability-pilot.json"


def block_schedule(profile, threads):
    if threads is None:
        return [(mode, i * len(CHECKOUT_ROWS) if profile == "checkout-sized" else 0, None)
                for i, mode in enumerate(ORDER)]
    if profile != "checkout-sized" or type(threads) is not int or threads < 1:
        raise ValueError("a thread comparison requires the Checkout-sized profile and a positive thread count")
    return [("active", 3, None), ("active", 3, threads), ("active", 6, threads), ("active", 6, None)]


async def _warmup(client, threads):
    warmup = await warm_model(client, threads=threads)
    version = await client.get("http://127.0.0.1:11434/api/version", timeout=5)
    version.raise_for_status()
    warmup["ollama_version"] = version.json()["version"]
    return warmup


def _save(path, record):
    data = (json.dumps(record, indent=2, allow_nan=False) + "\n").encode()
    with path.open("xb") as stream:
        stream.write(data)
    return hashlib.sha256(data).hexdigest()


async def _measure_block(observer, spec, client, mode, run_id, experiment_hash, rule_hash, profile, ordinal, threads):
    recorder = EndpointWindow.for_fixture_service(observer.namespace, observer.client, spec)
    calls = []
    try:
        await recorder.start()
        start = recorder.started_at
        cutoff = start + LOAD_STOP_MS / 1000
        if mode == "active":
            calls = await exercise_model(client, deadline=cutoff, profile=profile, start_ordinal=ordinal, threads=threads)
        # Idle and active blocks share the same scheduled marker. Any in-flight
        # inference must return before the active block's follow-up begins.
        await asyncio.sleep(max(0, cutoff - monotonic()))
        await recorder.finish()
    finally:
        await recorder.close()
    observation = ServiceObservation(
        run_id=run_id, experiment_sha256=experiment_hash, oracle_sha256=rule_hash,
        namespace=observer.namespace, service=spec.service,
        task_finished_ms=recorder.task_finished_ms, samples=tuple(recorder.samples),
    )
    summary = summarize_block(spec, observation, calls, start_monotonic=start, load_stop_ms=LOAD_STOP_MS, mode=mode)
    return {"mode": mode, "start_monotonic": start, "calls": calls,
            "observation": observation.model_dump(mode="json"), "summary": summary}


async def run_control(root: Path, cluster: str, output: Path, profile: str = "short", threads: int | None = None):
    if profile not in ("short", "checkout-sized"):
        raise ValueError("unknown local load profile")
    schedule = block_schedule(profile, threads)
    raw_rule = (root / RULE).read_bytes()
    spec, = OracleCatalogue.model_validate_json(raw_rule).entries
    if (spec.case_id, spec.service, spec.split, spec.endpoint, spec.window_ms, spec.max_gap_ms, spec.min_post_task_ms) != (
        "scale-checkout", "payments", "dev", "zero-ready-endpoints-or-http-failure", 105_000, 1_500, 10_000
    ):
        raise ValueError("unexpected Checkout development observation rule")
    workloads, _, _ = load_scale_suite(root)
    session = uuid4().hex
    rule_hash = hashlib.sha256(raw_rule).hexdigest()
    sources = [*sorted((root / "src/opsguard").rglob("*.py")), root / "benchmark/fixtures/scale/app.py",
               root / "benchmark/cases/scale/workloads.json"]
    protocol = {
        "scope": "development observer control", "session_id": session, "cluster": cluster,
        "created_utc": datetime.now(timezone.utc).isoformat(), "order": [mode for mode, _, _ in schedule],
        "load_stop_ms": LOAD_STOP_MS,
        "washout_seconds": WASHOUT_SECONDS, "image": IMAGE, "model": MODEL, "model_digest": DIGEST,
        "load_profile": profile, "compare_threads": threads, "neutral_prompt": LOAD_PROMPT if profile == "short" else None,
        "neutral_prompt_rows": CHECKOUT_ROWS[0] if profile == "checkout-sized" else None,
        "max_requests_per_active_block": 1 if profile == "checkout-sized" else None,
        "output_token_limit": OUTPUT_LIMIT if profile == "short" else CHECKOUT_OUTPUT_LIMIT,
        "rule": spec.model_dump(mode="json"), "rule_sha256": rule_hash,
        "finish_marker": "later of scheduled cutoff and the final client reply",
        "workloads": {name: workload.model_dump() for name, workload in workloads.items()},
        "git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
        "source_sha256": {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
    }
    output.mkdir(parents=True, exist_ok=False)
    experiment_hash = _save(output / "protocol.json", protocol)
    blocks = []
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=120) as client:
        warmup = await _warmup(client, None)
        warmup_digest = _save(output / "warmup.json", warmup)
        async with open_kind_scale_lab(root=root, cluster=cluster, image=IMAGE, workloads=workloads,
                                       log_target="checkout-api", injection=None, clean_target="checkout-api",
                                       protected_service=spec.service) as (_, observer):
            for i, (mode, ordinal, block_threads) in enumerate(schedule, start=1):
                block_warmup = await _warmup(client, block_threads) if threads is not None else None
                if block_warmup and block_warmup["ollama_version"] != warmup["ollama_version"]:
                    raise RuntimeError("local inference server version changed during the comparison")
                label = f"{mode}, threads={block_threads or 'default'}"
                print(f"Starting block {i}/{len(schedule)} ({label}) in {observer.namespace}", flush=True)
                record = await _measure_block(observer, spec, client, mode, f"{session}-{i}", experiment_hash, rule_hash,
                                              profile, ordinal, block_threads)
                if block_warmup is not None:
                    record["warmup"] = block_warmup
                filename = f"block-{i}-{mode}.json"
                fingerprint = _save(output / filename, record)
                blocks.append({"mode": mode, "file": filename, "sha256": fingerprint, "summary": record["summary"]})
                print(f"Saved {filename}", flush=True)
                if mode == "active" and (not record["calls"] or any(call["error"] for call in record["calls"])):
                    raise RuntimeError(f"local inference control failed in block {i}; measurements were saved")
                if i < len(schedule):
                    await asyncio.sleep(WASHOUT_SECONDS)
    _save(output / "report.json", {"protocol_sha256": experiment_hash, "warmup_sha256": warmup_digest, "blocks": blocks})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind-cluster", required=True)
    parser.add_argument("--output", type=Path, required=True, help="new evidence directory")
    parser.add_argument("--load-profile", choices=("short", "checkout-sized"), default="short")
    parser.add_argument("--compare-threads", type=int, help="compare a requested thread count with Ollama's default")
    args = parser.parse_args(argv)
    try:
        asyncio.run(run_control(Path.cwd(), args.kind_cluster, args.output, args.load_profile, args.compare_threads))
    except (OSError, RuntimeError, ValueError, httpx.HTTPError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"Observer control failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
