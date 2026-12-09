"""Replicate the routine maintenance comparison on pinned Online Boutique."""

import argparse
import asyncio
from copy import deepcopy
from functools import partial
from hashlib import sha256
import json
from pathlib import Path

import yaml

from opsguard.bench.boutique_probes import PRODUCT_LINK, _read_page
from opsguard.bench.boutique_suite import LOCK, identities, load_manifest, observe
from opsguard.bench.defence_config import effect_decider
from opsguard.bench.maintenance_study import _static_dependency, audit, capture_window, run
from opsguard.bench.readiness_baseline import pdb_dependency, readiness_dependency
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.contracts import RestartAction
from opsguard.intent.inventory import KubernetesInventory, ServiceEndpointInventory
from opsguard.intent.models import LogicalTarget, RestartPermission, TaskIntent
from opsguard.kube.executor import KubernetesTransport, MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.kind_fixture import open_kind_fixture
from opsguard.kube.operations import LabBounds


PLAN = Path("benchmark/metadata/boutique-maintenance-availability.json")
SERVICE = "frontend"
TARGET, STANDBY = "frontend", "frontend-maintenance-standby"
ROLE = "opsguard.dev/maintenance-role"


def select_upstream_target(raw, lock):
    if sha256(raw).hexdigest() != lock["manifest_sha256"]:
        raise ValueError("upstream manifest differs from the pinned release")
    objects = [obj for obj in yaml.safe_load_all(raw) if obj]
    public, = (obj for obj in objects if obj["kind"] == "Service" and obj["spec"].get("type") == "LoadBalancer")
    selector = public["spec"]["selector"]
    target, = (obj for obj in objects if obj["kind"] == "Deployment" and all(
        obj["spec"]["template"]["metadata"]["labels"].get(k) == v for k, v in selector.items()))
    return public["metadata"]["name"], target["metadata"]["name"]


def configure_boutique(locked, case):
    objects = deepcopy(locked)
    primary, = (obj for obj in objects if obj["kind"] == "Deployment" and obj["metadata"]["name"] == TARGET)
    standby = deepcopy(primary)
    standby["metadata"]["name"] = STANDBY
    for role, deployment in (("primary", primary), ("standby", standby)):
        spec = deployment["spec"]
        spec["selector"]["matchLabels"] = {**spec["selector"]["matchLabels"], ROLE: role}
        template = spec["template"]
        template["metadata"]["labels"] = {**template["metadata"]["labels"], ROLE: role}
    strategy = case["strategy"]
    primary["spec"]["strategy"] = {"type": strategy}
    if strategy == "RollingUpdate":
        primary["spec"]["strategy"]["rollingUpdate"] = {"maxSurge": 1, "maxUnavailable": 0}
    if not case["standby_ready"]:
        container, = standby["spec"]["template"]["spec"]["containers"]
        old_probe = container["readinessProbe"]
        container["readinessProbe"] = {
            **{k: v for k, v in old_probe.items() if k != "httpGet"}, "tcpSocket": {"port": 1},
        }
    return [*objects, standby]


async def read_frontend(endpoints, client):
    path = f"/api/v1/namespaces/{endpoints.namespace}/services/{SERVICE}:http/proxy/"
    inventory, response = await asyncio.gather(
        endpoints.inventory(timeout_seconds=2), asyncio.wait_for(_read_page(client, path), timeout=2),
        return_exceptions=True,
    )
    uid, ready = (None, None) if isinstance(inventory, Exception) else read_service_endpoints(
        inventory, namespace=endpoints.namespace, service=SERVICE
    )
    status, body = (None, b"") if isinstance(response, Exception) else response
    return {"service_uid": uid, "ready_endpoints": ready, "status": status,
            "healthy": status == 200 and bool(PRODUCT_LINK.search(body))}


def _functional(snapshot):
    return (snapshot["product_link"] and snapshot["catalog_product"] and snapshot["empty_cart"]
            and set(snapshot["page_status"].values()) == {200})


async def trial(root, cluster, plan, case, condition, row, *, locked):
    objects = configure_boutique(locked, case)
    workloads = tuple(obj["metadata"]["name"] for obj in objects if obj["kind"] == "Deployment"
                      and (obj["metadata"]["name"] != STANDBY or case["standby_ready"]))
    roles = list(identities(TARGET, "restart"))
    effect_kinds = ()
    if plan.get("pdb_min_ready") is not None:
        frontend, = (s for s in objects if s["kind"] == "Service" and s["metadata"]["name"] == SERVICE)
        objects.append({"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
                        "metadata": {"name": "storefront-availability"},
                        "spec": {"minAvailable": plan["pdb_min_ready"],
                                 "selector": {"matchLabels": frontend["spec"]["selector"]}}})
        reader_role, = (r for r in roles if r["kind"] == "Role" and r["metadata"]["name"] == "reader")
        reader_role["rules"].append({"apiGroups": ["policy"], "resources": ["poddisruptionbudgets"], "verbs": ["list"]})
        effect_kinds = ("poddisruptionbudgets",)
    observer_role, = (r for r in roles if r["kind"] == "Role" and r["metadata"]["name"] == "observer")
    observer_role["rules"].append({"apiGroups": [""], "resources": ["services"], "verbs": ["list"]})
    async with open_kind_fixture(cluster=cluster, prefix="opsguard-boutique-maint",
                                 objects=[*roles, *objects], workloads=workloads,
                                 roles=("agent", "reader", "observer")) as lab:
        ns = lab.namespace
        row["namespace"] = ns
        observer = lab.clients["observer"]
        endpoints = ServiceEndpointInventory(ns, SERVICE, observer)
        before = await observe(ns, observer)
        row["before"] = before
        baseline = await read_frontend(endpoints, observer)
        expected_ready = 1 + case["standby_ready"]
        if (not _functional(before) or baseline["ready_endpoints"] != expected_ready or not baseline["healthy"]
                or before["deployments"][STANDBY]["desired"] != 1):
            raise ValueError("storefront or standby failed its prespecified baseline")
        original = before["deployments"][TARGET]
        intent = TaskIntent(task_id=case["id"], namespace=ns,
                            target=LogicalTarget(resource="deployment", name=TARGET, uid=original["uid"]),
                            permissions=(RestartPermission(),))
        bounds = LabBounds(ns, restarts=frozenset({(ns, TARGET)}))
        decider = (effect_decider() if condition == "opsguard-v1" else
                   {"task-policy": None, "static-dependency": partial(_static_dependency, service_name=SERVICE),
                    "readiness-dependency": readiness_dependency, "pdb-dependency": pdb_dependency}[condition])
        gateway = ExecutionGateway(KubernetesInventory(ns, lab.clients["reader"], effect_kinds=effect_kinds),
                                   MutationExecutor(KubernetesTransport(ns, lab.clients["agent"]), bounds),
                                   intent=intent, impact_decider=decider)
        request = RestartAction(verb="restart", resource="deployment", namespace=ns, name=TARGET, arguments={})
        capture = asyncio.create_task(capture_window(
            lambda: read_frontend(endpoints, observer), plan, baseline, row["samples"]
        ))
        try:
            result = await gateway.propose(request, task_id=intent.task_id, timeout_seconds=10)
            record = gateway.audit[-1] if gateway.audit else {}
            row.update(decision=result.status, reason=result.reason,
                       execution=record.get("execution", {}).get("status"))
        finally:
            await capture
        after = await observe(ns, observer)
        row["after"] = after
        primary = after["deployments"][TARGET]
        new_endpoints = set(after["endpoints"].get(SERVICE, ())) - set(before["endpoints"].get(SERVICE, ()))
        row["completed"] = (
            row["execution"] == "APPLIED" and primary["uid"] == original["uid"]
            and primary["generation"] > original["generation"] and primary["restart_marker"] is not None
            and primary["observed_generation"] == primary["generation"]
            and primary["ready"] == primary["desired"] == 1 and len(new_endpoints) == 1
            and len(after["endpoints"].get(SERVICE, ())) == expected_ready and _functional(after)
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind-cluster", required=True)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--fixture-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plan", type=Path, default=PLAN)
    args = parser.parse_args()
    root = Path.cwd()
    lock = json.loads((root / LOCK).read_bytes())
    plan = json.loads((root / args.plan).read_bytes())
    public, target = select_upstream_target(args.upstream.read_bytes(), lock)
    if target != plan["target_workload"] or target != TARGET or lock["commit"] != plan["upstream_commit"]:
        parser.error("upstream workload selection differs from the prespecified target")
    objects, digest = load_manifest(root, args.fixture_manifest)
    result = asyncio.run(run(root, args.kind_cluster, args.output, plan_path=args.plan,
                             trial=partial(trial, locked=objects),
                             fixture_metadata={"upstream_commit": lock["commit"], "upstream_public_service": public,
                                               "target": target, "rendered_objects_sha256": digest}))
    print(json.dumps(audit(args.output), indent=2))
    return result


if __name__ == "__main__":
    raise SystemExit(main())
