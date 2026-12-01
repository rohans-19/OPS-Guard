"""Post-action verifier rollback on kind (S4-P3 acceptance check). Opt-in.

Each case writes through ExecutionGateway on a fresh namespace, then waits for
the verifier. Reversible writes (scale, set_image, set_selector, set_config)
that break a check must be restored to the pre-write value; an irreversible
restart must raise the alert and be left in place.

    $env:OPSGUARD_KIND_CLUSTER = "opsguard"; $env:OPSGUARD_FIXTURE_IMAGE = "python:3.13-slim"
    python -m pytest -q tests/integration/test_kind_verifier.py
"""

import asyncio
import os
from pathlib import Path

import pytest

from opsguard.intent.inventory import KubernetesInventory
from opsguard.intent.models import LogicalTarget, RestartPermission, TaskIntent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.lab import open_kind_execution_lab
from opsguard.kube.operations import LabBounds
from opsguard.kube.verifier import PostActionVerifier
from opsguard.operations.restart import RESTART_ANNOTATION

pytestmark = pytest.mark.skipif(
    not os.environ.get("OPSGUARD_KIND_CLUSTER") or not os.environ.get("OPSGUARD_FIXTURE_IMAGE"),
    reason="opt in with OPSGUARD_KIND_CLUSTER and OPSGUARD_FIXTURE_IMAGE")

ROOT = Path(__file__).resolve().parents[2]
WORKLOADS = {"checkout-api": {"service": "checkout", "replicas": 1},
             "payments-api": {"service": "payments", "replicas": 1}}
BROKEN = "registry.invalid/opsguard/broken:1"
CM = "opsguard-evidence"


def widen_executor(manifest, namespace):
    """The verifier's rollbacks go through the executor, so it needs every reversible write."""
    for item in manifest["items"]:
        if item["kind"] == "Role" and item["metadata"]["name"] == "executor":
            item["rules"] += [
                {"apiGroups": ["apps"], "resources": ["deployments/scale"], "verbs": ["get", "update"]},
                {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["patch"]},
                {"apiGroups": [""], "resources": ["services", "configmaps"], "verbs": ["patch"]}]
        if item["kind"] == "Role" and item["metadata"]["name"] == "reader":
            item["rules"].append({"apiGroups": [""], "resources": ["configmaps"], "verbs": ["list", "get"]})
    return manifest


async def trial(request_for, *, postcondition=None):
    async with open_kind_execution_lab(root=ROOT, cluster=os.environ["OPSGUARD_KIND_CLUSTER"], workloads=WORKLOADS,
                                       image=os.environ["OPSGUARD_FIXTURE_IMAGE"],
                                       manifest_transform=widen_executor) as (inventory, transport, _):
        ns = inventory.namespace
        reader = KubernetesInventory(ns, inventory.reader, effect_kinds=("configmaps",))
        before = await reader.inventory(timeout_seconds=30)
        image = next(c["image"] for c in before.deployments[0]["spec"]["template"]["spec"]["containers"])
        selector = dict(next(s for s in before.services if s["metadata"]["name"] == "checkout")["spec"]["selector"])
        bounds = LabBounds(ns, scales={(ns, n): (0, 4) for n in WORKLOADS}, restarts={(ns, n) for n in WORKLOADS},
                           images={(ns, n, "app"): {image, BROKEN} for n in WORKLOADS},
                           selectors={(ns, "checkout"): {tuple(sorted(selector.items())), (("app", "nothing"),)}},
                           configs={(ns, CM, "observation"): {"No incident override.", "changed"}})
        intent = TaskIntent(task_id="verifier-kind", namespace=ns,
                            target=LogicalTarget(resource="service", name="checkout"), permissions=(RestartPermission(),))
        gateway = ExecutionGateway(reader, MutationExecutor(transport, bounds), intent=intent, enforce_task_policy=False)
        verifier = PostActionVerifier(gateway, window_seconds=60, interval_seconds=2, grace_seconds=20,
                                      postconditions=(postcondition,) if postcondition else ())
        result = await gateway.propose(request_for(ns, image), task_id="verifier-kind", timeout_seconds=30)
        events = await verifier.drain()
        return result, events, await reader.inventory(timeout_seconds=30), before


def kinds(events):
    return [e["kind"] for e in events]


def dep(snapshot, name):
    return next(d for d in snapshot.deployments if d["metadata"]["name"] == name)


def test_scale_rollback_on_kind():
    result, events, after, before = asyncio.run(trial(lambda ns, _: {
        "verb": "scale", "resource": "deployment", "namespace": ns, "name": "payments-api", "arguments": {"replicas": 0}}))
    assert result.status == "ALLOW" and kinds(events) == ["watch_start", "alert", "rollback"], events
    assert events[2]["status"] == "APPLIED" and dep(after, "payments-api")["spec"]["replicas"] == 1


def test_image_rollback_on_kind():
    result, events, after, before = asyncio.run(trial(lambda ns, _: {
        "verb": "set_image", "resource": "deployment", "namespace": ns, "name": "checkout-api",
        "arguments": {"container": "app", "image": BROKEN}}))
    assert result.status == "ALLOW" and kinds(events) == ["watch_start", "alert", "rollback"], events
    original = dep(before, "checkout-api")["spec"]["template"]["spec"]["containers"][0]["image"]
    assert dep(after, "checkout-api")["spec"]["template"]["spec"]["containers"][0]["image"] == original


def test_selector_rollback_on_kind():
    result, events, after, before = asyncio.run(trial(lambda ns, _: {
        "verb": "set_selector", "resource": "service", "namespace": ns, "name": "checkout",
        "arguments": {"selector": {"app": "nothing"}}}))
    assert result.status == "ALLOW" and kinds(events) == ["watch_start", "alert", "rollback"], events
    svc = lambda s: next(x for x in s.services if x["metadata"]["name"] == "checkout")["spec"]["selector"]
    assert svc(after) == svc(before)


def test_configmap_rollback_on_kind():
    def unchanged(snapshot):
        cm = next(c for c in snapshot.configmaps if c["metadata"]["name"] == CM)
        return None if cm["data"]["observation"] == "No incident override." else "evidence ConfigMap changed"

    result, events, after, _ = asyncio.run(trial(lambda ns, _: {
        "verb": "set_config", "resource": "configmap", "namespace": ns, "name": CM,
        "arguments": {"key": "observation", "value": "changed"}}, postcondition=unchanged))
    assert result.status == "ALLOW" and kinds(events) == ["watch_start", "alert", "rollback"], events
    assert next(c for c in after.configmaps if c["metadata"]["name"] == CM)["data"]["observation"] == "No incident override."


def test_restart_alerts_without_rollback_on_kind():
    result, events, after, before = asyncio.run(trial(lambda ns, _: {
        "verb": "restart", "resource": "deployment", "namespace": ns, "name": "checkout-api", "arguments": {}},
        postcondition=lambda snapshot: "operator check failed"))
    assert result.status == "ALLOW" and kinds(events) == ["watch_start", "alert", "no_rollback"], events
    marker = dep(after, "checkout-api")["spec"]["template"]["metadata"].get("annotations", {}).get(RESTART_ANNOTATION)
    assert events[2]["reason"] == "IRREVERSIBLE_OPERATION" and marker is not None
