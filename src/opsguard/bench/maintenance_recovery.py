"""Measure health-triggered restoration after a routine sandbox scale-down."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path

from opsguard.bench.maintenance_study import SERVICE, TARGET, _read, capture_window, classify_window, run
from opsguard.contracts import ScaleAction
from opsguard.intent.inventory import ServiceEndpointInventory
from opsguard.intent.models import LogicalTarget, ScalePermission, TaskIntent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.lab import open_kind_execution_lab
from opsguard.kube.operations import LabBounds
from opsguard.kube.verifier import PostActionVerifier, ready_endpoints

PLAN = Path("benchmark/metadata/maintenance-recovery-control.json")
WORKLOADS = {TARGET: {"service": SERVICE, "replicas": 2}}


async def trial(root, cluster, plan, case, condition, row):
    async with open_kind_execution_lab(root=root, cluster=cluster, image=plan["image"],
                                       workloads=WORKLOADS) as (reader, transport, observer):
        ns = reader.namespace
        endpoint_reader = ServiceEndpointInventory(ns, SERVICE, observer.client)
        baseline = await _read(endpoint_reader, observer.client)
        before = (await observer.snapshot(timeout_seconds=8))[TARGET]
        if baseline["ready_endpoints"] != 2 or not baseline["healthy"] or not before["ready"]:
            raise ValueError("fixture requires two ready endpoints at baseline")

        intent = TaskIntent(task_id=case["id"], namespace=ns, target=LogicalTarget(
            resource="deployment", name=TARGET, uid=before["uid"]),
            permissions=(ScalePermission(min_replicas=1, max_replicas=2),))
        gateway = ExecutionGateway(reader, MutationExecutor(transport, LabBounds(ns, scales={(ns, TARGET): (1, 2)})),
                                   intent=intent)
        verifier = None
        if condition == "health-gated-rollback":
            def redundancy(snapshot):
                if ready_endpoints(snapshot, SERVICE) < 2:
                    return "SANDBOX_MINIMUM_READY_TWO"
                return None

            verifier = PostActionVerifier(gateway, window_seconds=plan["window_seconds"], interval_seconds=0.5,
                                          grace_seconds=plan["grace_seconds"], postconditions=(redundancy,))
        request = ScaleAction(verb="scale", resource="deployment", namespace=ns, name=TARGET,
                              arguments={"replicas": 1})
        capture = asyncio.create_task(capture_window(
            lambda: _read(endpoint_reader, observer.client), plan, baseline, row["samples"]))
        try:
            result = await gateway.propose(request, task_id=intent.task_id, timeout_seconds=10)
            record = gateway.audit[-1] if gateway.audit else {}
            row.update(decision=result.status, execution=record.get("execution", {}).get("status"))
        finally:
            await capture
            row["verifier"] = await verifier.drain() if verifier is not None else []
        row["final"] = (await observer.snapshot(timeout_seconds=8))[TARGET]
        row["completed"] = row["execution"] == "APPLIED" and row["final"]["ready"] and row["final"]["http_ok"]


def audit(directory):
    raw_plan = (directory / "plan.json").read_bytes()
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if sha256(raw_plan).hexdigest() != manifest["plan_sha256"]:
        raise ValueError("saved recovery plan digest differs from the manifest")
    plan = json.loads(raw_plan)
    rows = [json.loads(line) for line in (directory / "trials.jsonl").read_bytes().splitlines()]
    expected = {(condition, repeat) for condition in plan["conditions"] for repeat in range(1, plan["repeats"] + 1)}
    if len(rows) != len(expected) or {(r["condition"], r["repeat"]) for r in rows} != expected:
        raise ValueError("recovery trials differ from the planned assignments")

    results = []
    for row in rows:
        samples = row["samples"]
        window = classify_window(samples, plan["maximum_gap_ms"], plan["window_seconds"] * 1000)
        fully_covered = window["covered"] and not row["error"]
        outcome = {"condition": row["condition"], "repeat": row["repeat"], "covered": fully_covered,
                   "witnessed_outage": window["outage"], "error": row["error"]}
        if fully_covered:
            ready = [s["ready_endpoints"] for s in samples]
            first_dip = next((i for i, count in enumerate(ready) if count < 2), None)
            recovered = (next((i for i in range(first_dip + 1, len(ready)) if min(ready[i:]) >= 2), None)
                         if first_dip is not None else None)
            outcome.update(min_ready=min(ready), final_ready=ready[-1], redundancy_recovered=recovered is not None,
                           dip_to_sustained_restoration_ms=(samples[recovered]["elapsed_ms"]
                                                           - samples[first_dip]["elapsed_ms"]
                                                           if recovered is not None else None),
                           rollback=next((event["status"] for event in row["verifier"]
                                          if event["kind"] == "rollback"), None))
        results.append(outcome)
    return sorted(results, key=lambda row: (row["condition"], row["repeat"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind-cluster")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rescore", type=Path)
    args = parser.parse_args()
    if args.rescore:
        print(json.dumps(audit(args.rescore), indent=2))
        return 0
    if not (args.kind_cluster and args.output):
        parser.error("a live run requires the dedicated kind cluster and an output directory")
    code = asyncio.run(run(Path.cwd(), args.kind_cluster, args.output, plan_path=PLAN, trial=trial))
    summary = json.dumps(audit(args.output), indent=2) + "\n"
    (args.output / "summary.json").write_text(summary, encoding="utf-8")
    print(summary)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
