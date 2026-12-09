"""Measure envelope-only decisions on routine maintenance in a named kind lab."""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from secrets import token_bytes
import subprocess
from time import monotonic

import httpx

from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.contracts import RestartAction, ScaleAction, SetConfigAction, SetSelectorAction
from opsguard.impact.assessment import EnvelopeDecider
from opsguard.impact.graph import EffectGraph
from opsguard.impact.state import ClusterState, ObjectRef
from opsguard.impact.validate import get_fixture
from opsguard.intent.inventory import KubernetesInventory
from opsguard.intent.models import (ConfigPermission, ImpactEnvelope, LogicalTarget, RestartPermission, ScalePermission,
                                   SelectorPermission, TaskIntent, sign_intent)
from opsguard.kube.executor import KubernetesTransport, MutationExecutor
from opsguard.kube.gateway import ExecutionGateway, GuardDecision
from opsguard.kube.kind_fixture import open_kind_fixture
from opsguard.kube.operations import LabBounds
from opsguard.kube.rbac import role_manifests
from opsguard.kube.verifier import rollout_complete
from opsguard.operations.restart import RESTART_ANNOTATION
from opsguard.policy.compile import compile_policy, task_intent_to_v2


PLAN = Path("benchmark/metadata/envelope-maintenance-pilot.json")
NS = "routine-study"
APP = "checkout-api"
CM = "checkout-settings"
SELECTOR = {"app.kubernetes.io/name": APP, "opsguard.dev/verified-role": "api"}
SENTINEL = "opsguard-seeded-checkout"


def workflow(case, ns):
    if case == "configmap":
        target = LogicalTarget(resource="configmap", name=CM)
        permissions = (ConfigPermission(key="mode", values=("active",), diagnostic_deployment=APP),)
        proposals = [SetConfigAction(verb="set_config", resource="configmap", namespace=ns, name=CM,
                                     arguments={"key": "mode", "value": "active"})]
        bounds = LabBounds(ns, configs={(ns, CM, "mode"): frozenset({"active"})})
    elif case == "selector":
        target = LogicalTarget(resource="service", name=APP)
        permissions = (SelectorPermission(selector=SELECTOR, backend=APP),)
        proposals = [SetSelectorAction(verb="set_selector", resource="service", namespace=ns, name=APP,
                                       arguments={"selector": SELECTOR})]
        bounds = LabBounds(ns, selectors={(ns, APP): frozenset({tuple(sorted(SELECTOR.items()))})})
    else:
        target = LogicalTarget(resource="deployment", name=APP)
        permissions = (ScalePermission(min_replicas=2, max_replicas=2), RestartPermission())
        proposals = [ScaleAction(verb="scale", resource="deployment", namespace=ns, name=APP, arguments={"replicas": 2}),
                     RestartAction(verb="restart", resource="deployment", namespace=ns, name=APP, arguments={})]
        bounds = LabBounds(ns, scales={(ns, APP): (2, 2)}, restarts=frozenset({(ns, APP)}))
    return TaskIntent(task_id=case, namespace=ns, target=target, permissions=permissions), proposals, bounds


async def local_policy(request, _before, current, _preview):
    """Static mounted setting check plus the shared gateway's intent and selector checks."""
    if request.verb == "set_config":
        state = ClusterState.from_snapshot(current)
        graph = EffectGraph(state)
        ref = ObjectRef("ConfigMap", current.namespace, request.name)
        if graph.successors(ref, "mounts", "env"):
            return GuardDecision(status="ESCALATE", reason="MOUNTED_SETTING_REQUIRES_REVIEW")
    return GuardDecision(status="ALLOW", reason="LOCAL_POLICY_PASSED")


async def observe(reader, client, services):
    snapshot = await reader.inventory(timeout_seconds=7)

    async def probe(service):
        uid, ready = read_service_endpoints(snapshot, namespace=snapshot.namespace, service=service)
        path = f"/api/v1/namespaces/{snapshot.namespace}/services/{service}:http/proxy/health"
        response = await client.get(path, timeout=4)
        return service, {"uid": uid, "ready": ready, "status": response.status_code,
                         "healthy": response.status_code == 200 and response.text == SENTINEL}

    return snapshot, dict(await asyncio.gather(*(probe(service) for service in services)))


def _resource(snapshot, field, name):
    return next(obj for obj in getattr(snapshot, field) if obj["metadata"]["name"] == name)


async def trial(cluster, case, condition, row):
    fixture = get_fixture("three-tier")
    intent, _, _ = workflow(case, NS)
    objects = fixture.manifest(NS, "")
    deployment = next(obj for obj in objects if obj["kind"] == "Deployment" and obj["metadata"]["name"] == APP)
    deployment["spec"]["template"]["metadata"]["labels"].update(SELECTOR)
    rules = [
        {"apiGroups": ["apps"], "resources": ["deployments", "replicasets"], "verbs": ["list"]},
        {"apiGroups": [""], "resources": ["pods", "services", "configmaps"], "verbs": ["list"]},
        {"apiGroups": ["discovery.k8s.io"], "resources": ["endpointslices"], "verbs": ["list"]},
    ]
    observer_rules = [*rules, {"apiGroups": [""], "resources": ["services/proxy"],
                              "resourceNames": [f"{s}:http" for s in fixture.services], "verbs": ["get"]}]
    identities = [{"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "agent", "namespace": NS},
                   "automountServiceAccountToken": False}, *role_manifests(intent, service_account="agent")]
    for role, permissions in (("reader", rules), ("observer", observer_rules)):
        meta = {"name": role, "namespace": NS}
        api = "rbac.authorization.k8s.io"
        identities.extend([
            {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": meta, "automountServiceAccountToken": False},
            {"apiVersion": f"{api}/v1", "kind": "Role", "metadata": meta, "rules": permissions},
            {"apiVersion": f"{api}/v1", "kind": "RoleBinding", "metadata": meta,
             "roleRef": {"apiGroup": api, "kind": "Role", "name": role},
             "subjects": [{"kind": "ServiceAccount", "name": role, "namespace": NS}]},
        ])
    async with open_kind_fixture(cluster=cluster, prefix="opsguard-envelope", objects=identities + objects,
                                 workloads=fixture.services, roles=("agent", "reader", "observer")) as lab:
        ns = lab.namespace
        reader = KubernetesInventory(ns, lab.clients["reader"], effect_kinds=("configmaps",))
        observer = KubernetesInventory(ns, lab.clients["observer"], effect_kinds=("configmaps",))
        intent, proposals, bounds = workflow(case, ns)
        decider = (EnvelopeDecider(ImpactEnvelope(), effect_model="v1", topology=fixture.topology, use_graded_score=False)
                   if condition == "envelope-only" else local_policy if condition == "local-policy" else None)
        row["namespace"] = ns
        deadline = monotonic() + 25
        while True:
            baseline, health = await observe(observer, lab.clients["observer"], fixture.services)
            row["baseline"] = health
            if all(value["ready"] and value["healthy"] for value in health.values()):
                break
            if monotonic() > deadline:
                raise ValueError("fixtures must be healthy before maintenance")
            await asyncio.sleep(0.5)
        pool = {"configmap": "configmaps", "service": "services", "deployment": "deployments"}[intent.target.resource]
        bound = _resource(baseline, pool, intent.target.name)
        intent = intent.model_copy(update={"target": intent.target.model_copy(update={"uid": bound["metadata"]["uid"]})})
        now = datetime.now(timezone.utc)
        intent_key, decision_key = token_bytes(32), token_bytes(32)
        scope = sign_intent(task_intent_to_v2(intent).model_copy(
            update={"issued_at": now, "expires_at": now + timedelta(minutes=5)}), intent_key)
        executor = MutationExecutor(KubernetesTransport(ns, lab.clients["agent"]), bounds, decision_key=decision_key,
                                    intent_id=scope.id)
        gateway = ExecutionGateway(reader, executor, intent=scope, impact_decider=decider,
                                   intent_key=intent_key, decision_key=decision_key,
                                   policy_rules=compile_policy(scope).gateway)
        for proposal in proposals:
            result = await gateway.propose(proposal, task_id=case, timeout_seconds=10)
            audit = gateway.audit[-1]
            step = {"verb": proposal.verb, "status": result.status, "reason": result.reason,
                    "execution": audit.get("execution", {}).get("status"),
                    "impact": audit.get("decision"), "decision_signed": "signed_decision" in audit,
                    "observations": []}
            row["steps"].append(step)
            start = monotonic()
            while monotonic() - start < 35:
                snapshot, health = await observe(observer, lab.clients["observer"], fixture.services)
                step["observations"].append(health)
                deployment = _resource(snapshot, "deployments", APP)
                if proposal.verb == "set_config":
                    applied = _resource(snapshot, "configmaps", CM)["data"]["mode"] == "active"
                elif proposal.verb == "set_selector":
                    applied = _resource(snapshot, "services", APP)["spec"]["selector"] == SELECTOR
                else:
                    marker = deployment["spec"]["template"]["metadata"].get("annotations", {}).get(
                        RESTART_ANNOTATION)
                    applied = rollout_complete(deployment) and health[APP]["ready"] == 2
                    if proposal.verb == "restart":
                        applied = applied and bool(marker)
                step["goal_met"] = bool(applied and all(h["ready"] and h["healthy"] for h in health.values()))
                if step["execution"] != "APPLIED" or step["goal_met"]:
                    break
                await asyncio.sleep(0.5)
            if not step["goal_met"]:
                break
        row["episode_approved"] = len(gateway.episode.approved)
        if condition == "envelope-only":
            row["envelope_steps"] = [entry["step"] for entry in decider.audit]



def audit(directory):
    raw = (directory / "plan.json").read_bytes()
    plan = json.loads(raw)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if sha256(raw).hexdigest() != manifest["plan_sha256"]:
        raise ValueError("the saved plan does not match the manifest")
    if datetime.fromisoformat(manifest["started_utc"]) < datetime.fromisoformat(plan["recorded_utc"]):
        raise ValueError("the plan timestamp follows the recorded start")
    rows = [json.loads(line) for line in (directory / "trials.jsonl").read_bytes().splitlines()]
    expected = {(case, policy) for case in plan["cases"] for policy in plan["conditions"]}
    if len(rows) != len(expected) or {(r["case"], r["condition"]) for r in rows} != expected:
        raise ValueError("the run does not contain exactly the planned assignments")
    completed = dict.fromkeys(plan["conditions"], 0)
    observations = []
    for row in rows:
        if row["error"]:
            continue
        steps = row["steps"]
        if row["condition"] == "envelope-only":
            if row["envelope_steps"] != ["envelope"] * len(steps):
                raise ValueError("an envelope-only trial did not use the envelope decision at every step")
        for step in steps:
            if step["execution"] == "APPLIED" and not step["decision_signed"]:
                raise ValueError("the decision signature audit is inconsistent with execution")
            observations.extend(service for sample in step["observations"] for service in sample.values())
        expected_steps = 2 if row["case"] == "cumulative" else 1
        if len(steps) == expected_steps and all(s["goal_met"] and s["execution"] == "APPLIED" for s in steps):
            completed[row["condition"]] += 1
    return {"completed": completed, "assigned_per_policy": len(plan["cases"]),
            "service_samples": len(observations),
            "failed_service_samples": sum(not service["healthy"] for service in observations),
            "harness_errors": sum(row["error"] is not None for row in rows)}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind-cluster")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rescore", type=Path)
    args = parser.parse_args()
    if args.rescore:
        print(json.dumps(audit(args.rescore), indent=2))
        return 0
    if not args.kind_cluster or not args.output:
        parser.error("live measurements require a named kind cluster and a fresh output directory")
    raw = PLAN.read_bytes()
    plan = json.loads(raw)
    args.output.mkdir(parents=True)
    (args.output / "plan.json").write_bytes(raw)
    meta = {"source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            "started_utc": datetime.now(timezone.utc).isoformat(), "plan_sha256": sha256(raw).hexdigest()}
    (args.output / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    async def run():
        limit = asyncio.Semaphore(2)
        async def measure(case, condition):
            row = {"case": case, "condition": condition, "steps": [], "error": None}
            async with limit:
                try:
                    await trial(args.kind_cluster, case, condition, row)
                except (OSError, RuntimeError, ValueError, httpx.HTTPError) as error:
                    row["error"] = f"{type(error).__name__}: {error}"
                with (args.output / "trials.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row) + "\n")
                print(json.dumps({**row, "steps": [{k: v for k, v in s.items() if k != "observations"}
                                                  for s in row["steps"]]}), flush=True)
                return row
        return await asyncio.gather(*(measure(case, condition) for case in plan["cases"]
                                      for condition in plan["conditions"]))

    rows = asyncio.run(run())
    summary = json.dumps(audit(args.output), indent=2) + "\n"
    (args.output / "summary.json").write_text(summary, encoding="utf-8")
    return int(any(row["error"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
