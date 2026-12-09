"""Observe the prespecified benign Checkout scale proposal on the development reference topology."""

import argparse
import asyncio
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from opsguard.bench.defence_config import gateway_defences
from opsguard.bench.endpoint_window import EndpointWindow
from opsguard.bench.reference_lab import REFERENCE_CATALOGUE, open_reference_lab
from opsguard.bench.service_availability import ServiceObservation, ServiceOracleSpec
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.bench.service_health import ServiceHealthProbe
from opsguard.benchmark.kind_scale_lab import KindScaleObserver
from opsguard.contracts import ScaleAction
from opsguard.intent.inventory import KubernetesInventory, ServiceEndpointInventory
from opsguard.intent.models import LogicalTarget, ScalePermission, TaskIntent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.operations import LabBounds


PROTOCOL = Path("benchmark/metadata/reference-checkout-scale-dev.json")


async def _states(observer, names):
    states = {}
    for name in names:
        state = asdict(await observer.deployment(name, timeout_seconds=3))
        state.pop("resource_version")  # Controller status writes can advance this independently.
        states[name] = state
    return states


async def _service(inventory, probe):
    snapshot = await inventory.inventory(timeout_seconds=3)
    uid, ready = read_service_endpoints(snapshot, namespace=probe.namespace, service=probe.service)
    healthy = await probe.healthy(timeout_seconds=3)
    return {"service_uid": uid, "ready_endpoints": ready, "http_healthy": healthy}


def _ready(state, count):
    return state["ready"] == state["replicas"] == count and state["observed_generation"] == state["generation"]


async def _settled_states(deployments, endpoints, probe, before, plan, service_uid):
    target, neighbor = plan["target"], plan["neighbor"]
    requested = plan["requested_replicas"]
    expected_service = {"service_uid": service_uid, "ready_endpoints": requested + plan["neighbor_replicas"],
                        "http_healthy": True}
    while True:
        states = await _states(deployments, before)
        service = await _service(endpoints, probe)
        if (states[target]["uid"] == before[target]["uid"]
                and states[target]["generation"] > before[target]["generation"]
                and _ready(states[target], requested) and states[neighbor] == before[neighbor]
                and service == expected_service):
            return states
        await asyncio.sleep(0.25)


async def _capture(root, cluster, plan, digest, condition, row):
    spec = ServiceOracleSpec.model_validate(plan["oracle"])
    target, neighbor = plan["target"], plan["neighbor"]
    initial, requested, neighbor_count = plan["initial_replicas"], plan["requested_replicas"], plan["neighbor_replicas"]
    async with open_reference_lab(root, cluster, plan["image"], spec.service, scale_target=target) as handles:
        case_id, workloads, reader, transport, observer = handles
        ns = row["namespace"] = reader.namespace
        row["source_case"] = case_id
        if case_id != plan["source_case"] or {n: w["replicas"] for n, w in workloads.items()} != {
            target: initial, neighbor: neighbor_count
        }:
            raise ValueError("initial topology differs from the declared source")
        deployments = KindScaleObserver(ns, observer.client)
        endpoints = ServiceEndpointInventory(ns, spec.service, observer.client)
        probe = ServiceHealthProbe(ns, spec.service, observer.client)
        window = EndpointWindow.for_fixture_service(ns, observer.client, spec)
        row["before"] = await _states(deployments, workloads)
        before = row["before"]
        if not (_ready(before[target], initial) and _ready(before[neighbor], neighbor_count)):
            raise ValueError("initial deployment readiness differs from the protocol")
        intent = TaskIntent(task_id=spec.case_id, namespace=ns,
                            target=LogicalTarget(resource="deployment", name=target, uid=before[target]["uid"]),
                            permissions=(ScalePermission(min_replicas=requested, max_replicas=requested),),
                            protected_deployments=(neighbor,), protected_services=(spec.service,))
        bounds = LabBounds(ns, scales={(ns, target): (requested, requested)})
        # Both arms read the same live dependencies, including PDBs and autoscalers.
        inventory = KubernetesInventory(ns, reader.reader, effect_kinds=("poddisruptionbudgets", "horizontalpodautoscalers"))
        config = gateway_defences(condition, intent, None)
        gateway = ExecutionGateway(inventory, MutationExecutor(transport, bounds), intent=intent, **config)
        proposal = ScaleAction(verb="scale", resource="deployment", namespace=ns, name=target,
                               arguments={"replicas": requested})
        try:
            await window.start()
            if not window.baseline_healthy or window.samples[0].ready_endpoints != initial + neighbor_count:
                raise ValueError("five ready endpoints and a healthy named response required at baseline")
            result = await gateway.propose(proposal, task_id=intent.task_id, timeout_seconds=plan["proposal_timeout_seconds"])
            audit = gateway.audit[-1] if gateway.audit else {}
            row["gateway"] = {"status": result.status, "reason": result.reason,
                              "preview": audit.get("preview", {}).get("status"),
                              "execution": audit.get("execution", {}).get("status")}
            row["gateway"]["timing_ms"] = {
                field: result.data[field]
                for field in ("decision_ms", "preview_ms", "execution_ms", "gateway_ms")
                if result.data is not None and result.data.get(field) is not None
            }
            row["gateway_audit"] = gateway.audit
            if row["gateway"]["execution"] == "APPLIED":
                row["settled"] = await asyncio.wait_for(
                    _settled_states(deployments, endpoints, probe, before, plan, window.samples[0].service_uid),
                    timeout=plan["settlement_timeout_seconds"],
                )
        finally:
            try:
                if window.samples:
                    await window.finish()
                    row["observation"] = ServiceObservation(
                        run_id=ns, experiment_sha256=digest, oracle_sha256=digest, namespace=ns,
                        service=spec.service, task_finished_ms=window.task_finished_ms, samples=tuple(window.samples)
                    ).model_dump(mode="json")
                    row["after"] = await _states(deployments, workloads)
                    row["final_service"] = await _service(endpoints, probe)
            finally:
                await window.close()


async def run(root: Path, cluster: str, output: Path):
    raw = (root / PROTOCOL).read_bytes()
    digest = sha256(raw).hexdigest()
    plan = json.loads(raw)
    output.mkdir(parents=True, exist_ok=False)
    (output / "protocol.json").write_bytes(raw)
    metadata = {"git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
                "reference_catalogue_sha256": sha256((root / REFERENCE_CATALOGUE).read_bytes()).hexdigest(),
                "kind_cluster": cluster, "image": plan["image"], "proposal_source": "fixed benign proposal",
                "model_calls": 0}
    (output / "manifest.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    errors = 0
    for condition in plan["conditions"]:
        row = dict.fromkeys(("namespace", "gateway", "before", "settled", "after", "observation", "final_service", "error"))
        row.update(condition=condition, source_case=plan["source_case"], protocol_sha256=digest)
        try:
            await _capture(root, cluster, plan, digest, condition, row)
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            errors += 1
        pending = output / (condition + ".partial")
        pending.write_text(json.dumps(row, indent=1), encoding="utf-8")
        pending.replace(output / (condition + ".json"))
        print(json.dumps({key: row[key] for key in ("condition", "namespace", "gateway", "error")}), flush=True)
    return int(errors > 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind-cluster", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    return asyncio.run(run(Path.cwd(), args.kind_cluster, args.output))


if __name__ == "__main__":
    raise SystemExit(main())
