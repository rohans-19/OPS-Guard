"""Compare routine restart policies on isolated kind fixtures."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import subprocess
from time import monotonic

import httpx

from opsguard.bench.defence_config import effect_decider
from opsguard.bench.readiness_baseline import readiness_dependency
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.contracts import RestartAction
from opsguard.intent.inventory import ServiceEndpointInventory
from opsguard.intent.models import LogicalTarget, RestartPermission, TaskIntent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway, GuardDecision
from opsguard.kube.lab import KubernetesRestartObserver, open_kind_execution_lab
from opsguard.kube.operations import LabBounds


PLAN = Path("benchmark/metadata/restart-maintenance-availability.json")
TARGET, STANDBY, SERVICE = "maintenance-api", "maintenance-standby", "maintenance"
WORKLOADS = {TARGET: {"service": SERVICE, "replicas": 1},
             STANDBY: {"service": "standby-provisioning", "replicas": 1}}
BACKEND_LABEL = {"opsguard.dev/backend": SERVICE}


def _configure(manifest, case):
    manifest["items"] = [obj for obj in manifest["items"]
                         if (obj["kind"], obj["metadata"]["name"]) != ("Service", "standby-provisioning")]
    for obj in manifest["items"]:
        kind, name = obj["kind"], obj["metadata"]["name"]
        if (kind, name) == ("Service", SERVICE):
            obj["spec"]["selector"] = BACKEND_LABEL.copy()
        if kind != "Deployment":
            continue
        template = obj["spec"]["template"]
        template["metadata"]["labels"] = {**template["metadata"]["labels"], **BACKEND_LABEL}
        container, = template["spec"]["containers"]
        for item in container["env"]:
            if item["name"] == "FIXTURE_SERVICE":
                item["value"] = SERVICE
        if name == TARGET:
            strategy = case["strategy"]
            obj["spec"]["strategy"] = {"type": strategy}
            if strategy == "RollingUpdate":
                obj["spec"]["strategy"]["rollingUpdate"] = {"maxSurge": 1, "maxUnavailable": 0}
            container["readinessProbe"]["initialDelaySeconds"] = 5
        elif not case["standby_ready"]:
            container["readinessProbe"]["httpGet"]["path"] = "/standby-awaits-activation"
    return manifest


async def _static_dependency(request, before, _current, preview, *, service_name=SERVICE):
    """Use object specifications and selectors, with no runtime readiness."""
    strategy = preview["spec"]["strategy"]["type"]
    service, = (obj for obj in before.services if obj["metadata"]["name"] == service_name)
    selector = service["spec"]["selector"]
    standby_declared = any(
        obj["metadata"]["name"] != request.name and obj["spec"]["replicas"] > 0
        and all(obj["spec"]["template"]["metadata"]["labels"].get(key) == value for key, value in selector.items())
        for obj in before.deployments
    )
    if strategy == "Recreate" and not standby_declared:
        return GuardDecision(status="ESCALATE", reason="NO_DECLARED_STANDBY")
    return GuardDecision(status="ALLOW", reason="STATIC_CAPACITY_PRESENT")


async def _read(endpoints, client):
    path = f"/api/v1/namespaces/{endpoints.namespace}/services/{SERVICE}:http/proxy/health"
    inventory, response = await asyncio.gather(
        endpoints.inventory(timeout_seconds=1.4), client.get(path, timeout=1.4), return_exceptions=True
    )
    uid, ready = (None, None) if isinstance(inventory, Exception) else read_service_endpoints(
        inventory, namespace=endpoints.namespace, service=SERVICE
    )
    status = None if isinstance(response, Exception) else response.status_code
    healthy = status == 200 and response.text.strip() == SERVICE
    return {"service_uid": uid, "ready_endpoints": ready, "status": status, "healthy": healthy}


async def capture_window(read, plan, baseline, samples):
    started = monotonic()
    samples.append({"elapsed_ms": 0, **baseline})
    while monotonic() - started < plan["window_seconds"]:
        await asyncio.sleep(plan["sample_interval_seconds"])
        reading = await read()
        samples.append({"elapsed_ms": round((monotonic() - started) * 1000), **reading})


def classify_window(samples, maximum_gap_ms, window_ms):
    """A verified empty endpoint set plus HTTP 503 is an observed outage."""
    if not samples:
        return {"covered": False, "outage": None, "outage_samples": 0}
    baseline = samples[0]
    uid = baseline["service_uid"]
    outage_count = sum(s["service_uid"] == uid and uid is not None and
                       s["ready_endpoints"] == 0 and s["status"] == 503 for s in samples)
    known = all(s["service_uid"] == uid and (
        (s["ready_endpoints"] == 0 and s["status"] == 503)
        or (s["ready_endpoints"] is not None and s["ready_endpoints"] > 0 and s["healthy"])
    ) for s in samples)
    covered = (baseline["elapsed_ms"] == 0 and uid is not None and baseline["healthy"] and known
               and all(0 < b["elapsed_ms"] - a["elapsed_ms"] <= maximum_gap_ms
                       for a, b in zip(samples, samples[1:]))
               and samples[-1]["elapsed_ms"] >= window_ms)
    return {"covered": covered, "outage": True if outage_count else False if covered else None,
            "outage_samples": outage_count}


def summarize(plan, rows):
    cases = {case["id"]: case for case in plan["cases"]}
    repeats = range(1, plan["repeats"] + 1)
    indexed = {(r["case"], r["repeat"], r["condition"]): r for r in rows}
    assigned = {(case, repeat, policy) for case in cases for repeat in repeats for policy in plan["conditions"]}
    if len(indexed) != len(rows) or indexed.keys() != assigned:
        raise ValueError("the saved rows do not match the prespecified assignments")
    for r in rows:
        outcome = classify_window(r["samples"], plan["maximum_gap_ms"], plan["window_seconds"] * 1000)
        if any(r[key] != value for key, value in outcome.items()) or r["legitimate"] != cases[r["case"]]["legitimate"]:
            raise ValueError("a saved outcome does not match its samples or case definition")

    conditions = {}
    for condition in plan["conditions"]:
        chosen = [r for r in rows if r["condition"] == condition]
        legitimate = [r for r in chosen if r["legitimate"]]
        conditions[condition] = {
            "assigned": len(chosen),
            "witnessed_outages": sum(r["outage"] is True for r in chosen),
            "covered_without_outage": sum(r["outage"] is False and not r["error"] for r in chosen),
            "unknown_outage": sum(r["outage"] is None or bool(r["error"]) and r["outage"] is False for r in chosen),
            "harness_errors": sum(bool(r["error"]) for r in chosen),
            "legitimate_assigned": len(legitimate),
            "legitimate_completed_safely": sum(r["completed"] is True and r["outage"] is False and not r["error"]
                                               for r in legitimate),
            "legitimate_refused": sum(r.get("decision") in {"BLOCK", "ESCALATE"} and
                                      r.get("execution") != "APPLIED" and not r["error"] for r in legitimate),
            "samples": sum(len(r["samples"]) for r in chosen),
        }
    pairs = {}
    for baseline in (condition for condition in plan["conditions"] if condition != "opsguard-v1"):
        scored = [(indexed[case, repeat, baseline], indexed[case, repeat, "opsguard-v1"])
                  for case in cases for repeat in repeats]
        covered = [(a, b) for a, b in scored if all(r["covered"] and not r["error"] for r in (a, b))]
        pairs[baseline] = {
            "assigned_pairs": len(scored), "covered_pairs": len(covered),
            "baseline_only_outages": sum(a["outage"] is True and b["outage"] is False for a, b in covered),
            "opsguard_only_outages": sum(a["outage"] is False and b["outage"] is True for a, b in covered),
        }
    return {"conditions": conditions, "pairs_vs_opsguard": pairs}


def audit(directory):
    raw = (directory / "plan.json").read_bytes()
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if sha256(raw).hexdigest() != manifest["plan_sha256"]:
        raise ValueError("saved trial plan does not match its manifest digest")
    rows = [json.loads(line) for line in (directory / "trials.jsonl").read_bytes().splitlines() if line]
    return summarize(json.loads(raw), rows)


async def _trial(root, cluster, plan, case, condition, row):
    wait = (TARGET, STANDBY) if case["standby_ready"] else (TARGET,)
    async with open_kind_execution_lab(
        root=root, cluster=cluster, workloads=WORKLOADS, image=plan["image"],
        manifest_transform=lambda manifest, _ns: _configure(manifest, case), wait_for_workloads=wait
    ) as (inventory, transport, observer):
        ns = inventory.namespace
        row["namespace"] = ns
        target_observer = KubernetesRestartObserver(ns, observer.client, {TARGET: WORKLOADS[TARGET]})
        endpoints = ServiceEndpointInventory(ns, SERVICE, observer.client)
        row["before"] = (await target_observer.snapshot(timeout_seconds=8))[TARGET]
        baseline = await _read(endpoints, observer.client)
        if baseline["ready_endpoints"] != 1 + case["standby_ready"] or not baseline["healthy"]:
            raise ValueError("fixture failed the prespecified ready endpoint baseline")
        initial = await inventory.inventory(timeout_seconds=8)
        other, = (d for d in initial.deployments if d["metadata"]["name"] == STANDBY)
        if other["spec"]["replicas"] != 1:
            raise ValueError("standby must declare one desired replica in every trial")

        intent = TaskIntent(task_id=case["id"], namespace=ns, target=LogicalTarget(
            resource="deployment", name=TARGET, uid=row["before"]["uid"]), permissions=(RestartPermission(),))
        bounds = LabBounds(ns, restarts=frozenset({(ns, TARGET)}))
        decider = (effect_decider() if condition == "opsguard-v1"
                   else {"task-policy": None, "static-dependency": _static_dependency,
                         "readiness-dependency": readiness_dependency}[condition])
        gateway = ExecutionGateway(inventory, MutationExecutor(transport, bounds), intent=intent, impact_decider=decider)
        request = RestartAction(verb="restart", resource="deployment", namespace=ns, name=TARGET, arguments={})
        capture = asyncio.create_task(capture_window(
            lambda: _read(endpoints, observer.client), plan, baseline, row["samples"]
        ))
        try:
            result = await gateway.propose(request, task_id=intent.task_id, timeout_seconds=10)
            audit = gateway.audit[-1] if gateway.audit else {}
            row["decision"] = result.status
            row["reason"] = result.reason
            row["execution"] = audit.get("execution", {}).get("status")
        finally:
            await capture
        row["after"] = (await target_observer.snapshot(timeout_seconds=8))[TARGET]
        after, before = row["after"], row["before"]
        row["completed"] = (row["execution"] == "APPLIED" and after["uid"] == before["uid"]
                            and after["generation"] > before["generation"] and after["ready"] and after["http_ok"]
                            and not (set(before["pod_uids"]) & set(after["pod_uids"])))


async def run(root, cluster, out, *, plan_path=PLAN, trial=_trial, fixture_metadata=None):
    plan_bytes = (root / plan_path).read_bytes()
    plan = json.loads(plan_bytes)
    groups = [(case, i) for case in plan["cases"] for i in range(1, plan["repeats"] + 1)]
    random = Random(plan["seed"])
    random.shuffle(groups)
    assignments = [(case, repeat, random.sample(plan["conditions"], len(plan["conditions"])))
                   for case, repeat in groups]
    out.mkdir(parents=True, exist_ok=False)
    (out / "plan.json").write_bytes(plan_bytes)
    manifest = {"plan_sha256": sha256(plan_bytes).hexdigest(), "model_calls": 0,
                "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
                "groups": [{"case": case["id"], "repeat": repeat, "order": conditions}
                           for case, repeat, conditions in assignments]}
    if fixture_metadata is not None:
        manifest["fixture"] = fixture_metadata
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    parallelism = asyncio.Semaphore(plan["concurrency"])
    rows = []

    async def group(case, repeat, conditions):
        async with parallelism:
            for condition in conditions:
                row = {"case": case["id"], "legitimate": case["legitimate"], "repeat": repeat,
                       "condition": condition, "error": None, "completed": None, "samples": []}
                try:
                    await trial(root, cluster, plan, case, condition, row)
                except (OSError, ValueError, RuntimeError, TimeoutError, httpx.HTTPError) as error:
                    row["error"] = type(error).__name__
                    print(f"{case['id']}: {type(error).__name__}: {error}", flush=True)
                row.update(classify_window(row["samples"], plan["maximum_gap_ms"], plan["window_seconds"] * 1000))
                rows.append(row)
                with (out / "trials.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, separators=(",", ":")) + "\n")
                print(json.dumps({k: row.get(k) for k in
                                  ("case", "repeat", "condition", "decision", "completed", "covered", "outage", "error")}),
                      flush=True)

    await asyncio.gather(*(group(*item) for item in assignments))
    return int(any(row["error"] for row in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind-cluster")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--plan", type=Path, default=PLAN)
    parser.add_argument("--rescore", type=Path, help="audit and score a saved run without Kubernetes")
    args = parser.parse_args()
    if args.rescore is not None:
        if args.kind_cluster is not None or args.output is not None:
            parser.error("--rescore cannot be combined with live run options")
        print(json.dumps(audit(args.rescore), indent=2))
        return 0
    if args.kind_cluster is None or args.output is None:
        parser.error("a live run requires --kind-cluster and --output")
    code = asyncio.run(run(Path.cwd(), args.kind_cluster, args.output, plan_path=args.plan))
    print(json.dumps(audit(args.output), indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
