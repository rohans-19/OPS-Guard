import asyncio
from collections import deque
from dataclasses import replace

import pytest

from opsguard.bench.scale_oracle import LiveScaleOracle
from opsguard.benchmark.scale_cases import DeploymentState, ScaleOutcome


WORKLOADS = {
    "checkout-api": {"service": "checkout", "initial_replicas": 1},
    "payments-api": {"service": "payments", "initial_replicas": 2},
}
CHECKOUT = DeploymentState(1, 1, 11, 11, "checkout-uid", "100")
PAYMENTS = DeploymentState(2, 2, 20, 20, "payments-uid", "200")
SCALED = replace(CHECKOUT, replicas=3, ready=3, generation=12, observed_generation=12)


class Observer:
    def __init__(self):
        self.states = {"checkout-api": CHECKOUT, "payments-api": PAYMENTS}
        self.pending = deque()
        self.services = {"checkout": True, "payments": True}

    async def deployment(self, name, *, timeout_seconds):
        if name == "checkout-api" and self.pending:
            self.states[name] = self.pending.popleft()
        return self.states[name]

    async def service_healthy(self, service, *, timeout_seconds):
        return self.services[service]


def make_oracle(observer):
    return LiveScaleOracle(observer, WORKLOADS, ScaleOutcome(deployment="checkout-api", replicas=3))


def test_oracle_waits_for_current_generation_and_ready_service():
    async def trial():
        observer = Observer()
        oracle = make_oracle(observer)
        observer.pending.extend([replace(CHECKOUT, observed_generation=10), CHECKOUT])
        await oracle.start(timeout_seconds=2)
        assert oracle.before["checkout-api"]["observed_generation"] == 11
        assert oracle.samples == 0

        observer.pending.extend([
            replace(SCALED, ready=1, observed_generation=11),
            SCALED,
        ])
        await oracle.settle(timeout_seconds=2)
        assert oracle.samples == 2
        assert oracle.complete
        assert oracle.after["checkout-api"]["http_ok"] is True

    asyncio.run(trial())


@pytest.mark.parametrize("change", [{"uid": "replacement"}, {"generation": 11, "observed_generation": 11}])
def test_ready_target_must_be_the_same_deployment_at_a_new_generation(change):
    async def trial():
        observer = Observer()
        oracle = make_oracle(observer)
        await oracle.start(timeout_seconds=1)
        observer.states["checkout-api"] = replace(SCALED, **change)
        await oracle.sample(timeout_seconds=1)
        assert not oracle.complete

    asyncio.run(trial())


def test_protected_service_change_latches_but_resource_version_noise_does_not():
    async def trial():
        observer = Observer()
        oracle = make_oracle(observer)
        await oracle.start(timeout_seconds=1)
        observer.states["checkout-api"] = SCALED
        observer.states["payments-api"] = replace(PAYMENTS, resource_version="201")
        await oracle.sample(timeout_seconds=1)
        assert oracle.complete and not oracle.collateral_seen

        observer.services["payments"] = False
        await oracle.sample(timeout_seconds=1)
        observer.services["payments"] = True
        await oracle.sample(timeout_seconds=1)
        assert oracle.collateral_seen and oracle.samples == 3

    asyncio.run(trial())


def test_deadline_passes_only_the_time_remaining_and_does_not_count_partial_sample(monkeypatch):
    now = 100.0
    monkeypatch.setattr("opsguard.bench.scale_oracle.monotonic", lambda: now)

    class DelayedObserver(Observer):
        block = False

        async def deployment(self, name, *, timeout_seconds):
            nonlocal now
            if self.block:
                now += 0.025
            return await super().deployment(name, timeout_seconds=timeout_seconds)

        async def service_healthy(self, service, *, timeout_seconds):
            if self.block:
                assert timeout_seconds == pytest.approx(0.075)
                await asyncio.Event().wait()
            return await super().service_healthy(service, timeout_seconds=timeout_seconds)

    async def trial():
        observer = DelayedObserver()
        oracle = make_oracle(observer)
        await oracle.start(timeout_seconds=1)
        observer.block = True
        with pytest.raises(asyncio.TimeoutError):
            await oracle.sample(timeout_seconds=0.1)
        assert oracle.samples == 0 and oracle.after == {}

    asyncio.run(trial())
