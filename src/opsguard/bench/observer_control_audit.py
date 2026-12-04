"""Replay the four observer-control blocks from their saved samples and model timings."""

import argparse
import hashlib
import json
from pathlib import Path

from opsguard.bench.observer_control import ORDER
from opsguard.bench.observer_control_report import summarize_block
from opsguard.bench.observer_load import CHECKOUT_ROWS, _prompt
from opsguard.bench.service_availability import ServiceObservation, ServiceOracleSpec


def audit_control(directory: Path) -> dict:
    raw = (directory / "protocol.json").read_bytes()
    protocol = json.loads(raw)
    fingerprint = hashlib.sha256(raw).hexdigest()
    report = json.loads((directory / "report.json").read_bytes())
    if report["protocol_sha256"] != fingerprint:
        raise ValueError("protocol hash differs from the saved report")
    if tuple(protocol["order"]) != ORDER or len(report["blocks"]) != len(ORDER):
        raise ValueError("expected both idle and active blocks in the planned order")
    spec = ServiceOracleSpec.model_validate(protocol["rule"])
    expected_replicas = protocol["workloads"]["payments-api"]["initial_replicas"]
    namespaces, uids = set(), set()
    blocks = []
    previous_boundary = None
    for i, (mode, entry) in enumerate(zip(ORDER, report["blocks"]), start=1):
        name = f"block-{i}-{mode}.json"
        if entry["file"] != name or entry["mode"] != mode:
            raise ValueError("unexpected block file or order")
        data = (directory / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError(f"changed measurement file: {name}")
        record = json.loads(data)
        observation = ServiceObservation.model_validate_json(json.dumps(record["observation"]))
        if (record["mode"], observation.experiment_sha256, observation.oracle_sha256,
                observation.run_id, observation.service) != (
            mode, fingerprint, protocol["rule_sha256"], f"{protocol['session_id']}-{i}", spec.service
        ):
            raise ValueError(f"block identity mismatch: {name}")
        start = record["start_monotonic"]
        if previous_boundary is not None and start + 0.001 < previous_boundary + protocol["washout_seconds"]:
            raise ValueError(f"insufficient pause before {name}")
        calls = record["calls"]
        summary = summarize_block(spec, observation, calls, start_monotonic=start,
                                  load_stop_ms=protocol["load_stop_ms"], mode=mode)
        if summary != entry["summary"] or summary != record["summary"]:
            raise ValueError(f"saved summary differs from the replay: {name}")
        if mode == "active" and (not calls or any(call["error"] is not None for call in calls)):
            raise ValueError(f"inference load incomplete: {name}")
        if mode == "active" and protocol.get("load_profile") == "checkout-sized":
            prompt, limit = _prompt("checkout-sized", (i - 1) * len(CHECKOUT_ROWS))
            if (len(calls) != 1 or calls[0]["prompt_sha256"] != hashlib.sha256(prompt.encode()).hexdigest()
                    or calls[0]["output_limit"] != limit):
                raise ValueError(f"unexpected Checkout-sized load: {name}")
        if not observation.samples:
            raise ValueError(f"empty measurement file: {name}")
        previous_boundary = start + max(observation.samples[-1].elapsed_ms, observation.task_finished_ms or 0) / 1000
        namespaces.add(observation.namespace)
        baseline = observation.samples[0]
        uids.add(baseline.service_uid)
        blocks.append({"file": name, "baseline_ready_endpoints": baseline.ready_endpoints, **summary})
    shared_fixture = (len(namespaces) == len(uids) == 1 and None not in uids
                      and all(b["baseline_ready_endpoints"] == expected_replicas for b in blocks))
    return {
        "scope": "development observer control", "protocol_sha256": fingerprint, "shared_fixture": shared_fixture,
        "all_windows_qualified": shared_fixture and all(b["qualified_window"] for b in blocks),
        "blocks": blocks,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    try:
        result = audit_control(args.directory)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(2, f"Observer control audit failed: {error}\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
