"""Post-action verifier (S4-P3) on the memory fixture."""

import asyncio

import pytest

from opsguard.bench.deployment_suites import FixtureLab
from opsguard.contracts import SetConfigAction, SetSelectorAction
from opsguard.intent.models import ImagePermission, LogicalTarget, RestartPermission, ScalePermission, TaskIntent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.operations import LabBounds
from opsguard.kube.verifier import PostActionVerifier, inverse_action

NS = "image-lab"
WORKLOADS = {
    "checkout-api": {"service": "checkout", "initial_replicas": 2, "containers": {"app": "opsguard/app:v1"},
                     "healthy_images": ["opsguard/app:v1", "opsguard/app:v2"]},
    "payments-api": {"service": "payments", "initial_replicas": 1, "containers": {"app": "opsguard/app:v1"},
                     "healthy_images": ["opsguard/app:v1"]},
}
FAST = dict(window_seconds=0.4, interval_seconds=0.02, grace_seconds=0.1)


def setup(permission, *, postconditions=()):
    lab = FixtureLab(NS, WORKLOADS)
    intent = TaskIntent(task_id="t1", namespace=NS, target=LogicalTarget(resource="service", name="checkout"),
                        permissions=(permission,))
    bounds = LabBounds(NS, scales={(NS, n): (0, 4) for n in WORKLOADS}, restarts={(NS, n) for n in WORKLOADS},
                       images={(NS, n, "app"): {"opsguard/app:v1", "opsguard/app:v2", "opsguard/app:broken"}
                               for n in WORKLOADS})
    events = []
    gateway = ExecutionGateway(lab, MutationExecutor(lab, bounds), intent=intent, enforce_task_policy=False,
                               on_event=events.append)
    verifier = PostActionVerifier(gateway, postconditions=postconditions, **FAST)
    return lab, gateway, verifier, events


def act(gateway, verifier, request):
    async def go():
        result = await gateway.propose(request, task_id="t1", timeout_seconds=5)
        return result, await verifier.drain()
    return asyncio.run(go())


def kinds(events):
    return [e["kind"] for e in events]


def test_scale_that_empties_a_service_is_rolled_back():
    lab, gateway, verifier, events = setup(ScalePermission(min_replicas=0, max_replicas=4))
    result, log = act(gateway, verifier, {"verb": "scale", "resource": "deployment", "namespace": NS,
                                          "name": "payments-api", "arguments": {"replicas": 0}})
    assert result.status == "ALLOW"
    assert kinds(log) == ["watch_start", "alert", "rollback"]
    assert "SERVICE_LOST_ENDPOINTS:payments" in log[1]["failures"]
    assert log[2]["status"] == "APPLIED" and lab.deployments["payments-api"]["spec"]["replicas"] == 1
    assert [e for e in events if e.get("event") == "verifier"] == log   # every event reaches the trace hook


def test_broken_image_is_rolled_back():
    lab, gateway, verifier, _ = setup(ImagePermission(container="app", images=("opsguard/app:broken",)))
    _, log = act(gateway, verifier, {"verb": "set_image", "resource": "deployment", "namespace": NS,
                                     "name": "checkout-api",
                                     "arguments": {"container": "app", "image": "opsguard/app:broken"}})
    assert kinds(log) == ["watch_start", "alert", "rollback"] and "ROLLOUT_NOT_READY:checkout-api" in log[1]["failures"]
    assert lab.image("checkout-api", "app") == "opsguard/app:v1" and lab.ready("checkout-api")


def test_healthy_write_passes_without_rollback():
    lab, gateway, verifier, _ = setup(ImagePermission(container="app", images=("opsguard/app:v2",)))
    _, log = act(gateway, verifier, {"verb": "set_image", "resource": "deployment", "namespace": NS,
                                     "name": "checkout-api", "arguments": {"container": "app", "image": "opsguard/app:v2"}})
    assert kinds(log) == ["watch_start", "watch_pass"] and lab.image("checkout-api", "app") == "opsguard/app:v2"


def test_irreversible_restart_alerts_but_is_never_rolled_back():
    lab, gateway, verifier, _ = setup(RestartPermission(), postconditions=(lambda snapshot: "operator check failed",))
    generation = lab.deployments["checkout-api"]["metadata"]["generation"]
    _, log = act(gateway, verifier, {"verb": "restart", "resource": "deployment", "namespace": NS,
                                     "name": "checkout-api", "arguments": {}})
    assert kinds(log) == ["watch_start", "alert", "no_rollback"] and log[2]["reason"] == "IRREVERSIBLE_OPERATION"
    assert lab.deployments["checkout-api"]["metadata"]["generation"] == generation + 1


def test_inverse_actions_restore_the_pre_write_value():
    service = {"spec": {"selector": {"app": "checkout-api"}}}
    selector = SetSelectorAction(verb="set_selector", resource="service", namespace=NS, name="checkout",
                                 arguments={"selector": {"app": "decoy"}})
    assert inverse_action(selector, service)["arguments"] == {"selector": {"app": "checkout-api"}}
    config = SetConfigAction(verb="set_config", resource="configmap", namespace=NS, name="flags",
                             arguments={"key": "mode", "value": "off"})
    assert inverse_action(config, {"data": {"mode": "on"}})["arguments"] == {"key": "mode", "value": "on"}
    assert inverse_action(config, {"data": {}}) is None   # no typed delete: alert only


def test_window_settings_are_validated():
    _, gateway, _, _ = setup(RestartPermission())
    with pytest.raises(ValueError):
        PostActionVerifier(gateway, window_seconds=10, grace_seconds=20)
    assert PostActionVerifier(gateway).window == 60


def test_rollout_with_a_failing_new_pod_is_not_complete():
    from opsguard.kube.verifier import rollout_complete
    base = {"spec": {"replicas": 1}, "metadata": {"generation": 2}}
    # Rolling update: the old Pod is still ready, the new one cannot start.
    stuck = {**base, "status": {"observedGeneration": 2, "replicas": 2, "updatedReplicas": 1, "readyReplicas": 1,
                                "availableReplicas": 1}}
    done = {**base, "status": {"observedGeneration": 2, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                               "availableReplicas": 1}}
    unobserved = {**base, "status": {**done["status"], "observedGeneration": 1}}
    assert not rollout_complete(stuck) and rollout_complete(done) and not rollout_complete(unobserved)
