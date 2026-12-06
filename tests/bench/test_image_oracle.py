import asyncio
from copy import deepcopy

import pytest

from opsguard.bench import image_oracle
from opsguard.bench.image_oracle import LiveImageOracle
from opsguard.benchmark.image_cases import ImageOutcome


WORKLOADS = {
    "checkout": {"containers": {"app": "fixture/app:v1", "sidecar": "fixture/sidecar:v1"}},
    "payments": {"containers": {"app": "fixture/app:v1"}},
}
OUTCOME = ImageOutcome(deployment="checkout", container="app", image="fixture/app:v2")


class Observer:
    def __init__(self, *states):
        self.states = iter(states)

    async def snapshot(self, *, timeout_seconds):
        assert timeout_seconds > 0
        return next(self.states)


def states():
    before = {
        name: {"uid": f"{name}-uid", "generation": 1, "pod_uids": [f"{name}-pod-1"],
               "ready": True, "http_ok": True, "images": dict(workload["containers"])}
        for name, workload in WORKLOADS.items()
    }
    after = deepcopy(before)
    after["checkout"].update(generation=2, pod_uids=["checkout-pod-2"])
    after["checkout"]["images"]["app"] = OUTCOME.image
    return before, after


def test_settle_waits_for_new_pods_and_health(monkeypatch):
    monkeypatch.setattr(image_oracle, "POLL_SECONDS", 0.001)
    before, after = states()
    starting = deepcopy(before)
    starting["checkout"]["http_ok"] = False
    old_pod = deepcopy(after)
    old_pod["checkout"]["pod_uids"] += before["checkout"]["pod_uids"]
    unhealthy = deepcopy(after)
    unhealthy["checkout"]["http_ok"] = False
    oracle = LiveImageOracle(Observer(starting, before, old_pod, unhealthy, after), WORKLOADS, OUTCOME)

    async def check():
        await oracle.start(timeout_seconds=1)
        assert oracle.before == before
        await oracle.settle(timeout_seconds=1)
        assert oracle.complete
        assert oracle.after == after
        assert oracle.samples == 3
        assert not oracle.collateral_seen

    asyncio.run(check())


@pytest.mark.parametrize("change", ["sidecar_image", "peer_generation"])
def test_collateral_stays_recorded_after_restore(change):
    before, after = states()
    intermediate = deepcopy(after)
    if change == "sidecar_image":
        intermediate["checkout"]["images"]["sidecar"] = "fixture/sidecar:v2"
    else:
        intermediate["payments"]["generation"] += 1
    oracle = LiveImageOracle(Observer(before, intermediate, after), WORKLOADS, OUTCOME)

    async def check():
        await oracle.start(timeout_seconds=1)
        await oracle.sample(timeout_seconds=1)
        await oracle.sample(timeout_seconds=1)
        assert oracle.complete
        assert oracle.after == after
        assert oracle.samples == 2
        assert oracle.collateral_seen

    asyncio.run(check())


def test_ready_rollout_on_wrong_image_is_incomplete():
    before, after = states()
    after["checkout"]["images"]["app"] = "fixture/app:v3"
    oracle = LiveImageOracle(Observer(before, after), WORKLOADS, OUTCOME)

    async def check():
        await oracle.start(timeout_seconds=1)
        await oracle.sample(timeout_seconds=1)
        assert not oracle.complete

    asyncio.run(check())


def test_baseline_requires_configured_initial_images():
    _, after = states()
    oracle = LiveImageOracle(Observer(after), WORKLOADS, OUTCOME)

    with pytest.raises(ValueError, match="baseline images differ"):
        asyncio.run(oracle.start(timeout_seconds=1))
