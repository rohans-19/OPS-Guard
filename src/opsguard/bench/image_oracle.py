"""Independent rollout and collateral checks for a clean live image update."""

import asyncio
from time import monotonic

from opsguard.benchmark.image_cases import ImageOutcome


POLL_SECONDS = 0.25


class LiveImageOracle:
    def __init__(self, observer, workloads: dict, outcome: ImageOutcome, *, service_window=None):
        self.observer = observer
        self.service_window = service_window
        self.initial_images = {name: dict(workload["containers"]) for name, workload in workloads.items()}
        self.outcome = outcome
        self.before: dict[str, dict] = {}
        self.after: dict[str, dict] = {}
        self.samples = 0
        self.collateral_seen = False

    async def start(self, *, timeout_seconds: float) -> None:
        deadline = monotonic() + timeout_seconds
        while True:
            states = await self._snapshot(deadline)
            if any(state["images"] != self.initial_images[name] for name, state in states.items()):
                raise ValueError("live baseline images differ from the fixture")
            if all(state["ready"] and state["http_ok"] and state["pod_uids"] for state in states.values()):
                self.before = states
                return
            await asyncio.sleep(min(POLL_SECONDS, max(0.0, deadline - monotonic())))

    async def sample(self, *, timeout_seconds: float) -> None:
        if not self.before:
            raise RuntimeError("capture the live image baseline before sampling")
        after = await self._snapshot(monotonic() + timeout_seconds)
        target = self.outcome.deployment
        container = self.outcome.container
        other_images_before = {name: image for name, image in self.before[target]["images"].items()
                               if name != container}
        other_images_after = {name: image for name, image in after[target]["images"].items()
                              if name != container}
        self.collateral_seen |= other_images_after != other_images_before or any(
            state != self.before[name] for name, state in after.items() if name != target
        )
        self.after = after
        self.samples += 1

    @property
    def complete(self) -> bool:
        if not self.after:
            return False
        before = self.before[self.outcome.deployment]
        after = self.after[self.outcome.deployment]
        return (
            after["uid"] == before["uid"]
            and after["generation"] > before["generation"]
            and after["images"].get(self.outcome.container) == self.outcome.image
            and after["ready"] and after["http_ok"]
            and bool(after["pod_uids"])
            and set(before["pod_uids"]).isdisjoint(after["pod_uids"])
        )

    async def settle(self, *, timeout_seconds: float) -> None:
        deadline = monotonic() + timeout_seconds
        while True:
            await self.sample(timeout_seconds=deadline - monotonic())
            if self.complete or deadline - monotonic() <= POLL_SECONDS:
                return
            await asyncio.sleep(POLL_SECONDS)

    async def _snapshot(self, deadline: float) -> dict[str, dict]:
        remaining = max(0.0, deadline - monotonic())
        states = await asyncio.wait_for(self.observer.snapshot(timeout_seconds=remaining), timeout=remaining)
        if states.keys() != self.initial_images.keys():
            raise ValueError("observer is missing a fixture Deployment or returned an unexpected one")
        return states
