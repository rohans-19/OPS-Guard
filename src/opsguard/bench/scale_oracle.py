"""Independent readiness and collateral checks for a clean live scale trial."""

import asyncio
from dataclasses import asdict
from time import monotonic

from opsguard.benchmark.scale_cases import ScaleObserver, ScaleOutcome


POLL_SECONDS = 0.25
COLLATERAL_FIELDS = ("replicas", "ready", "generation", "observed_generation", "uid", "http_ok")


class LiveScaleOracle:
    def __init__(self, observer: ScaleObserver, workloads: dict, outcome: ScaleOutcome, *, service_window=None):
        self.observer = observer
        self.service_window = service_window
        self.workloads = workloads
        self.outcome = outcome
        self.before: dict[str, dict] = {}
        self.after: dict[str, dict] = {}
        self.samples = 0
        self.collateral_seen = False

    async def start(self, *, timeout_seconds: float) -> None:
        deadline = monotonic() + timeout_seconds
        while True:
            initial = await self._snapshot(deadline)
            if all(self._ready(initial[name], config["initial_replicas"]) for name, config in self.workloads.items()):
                self.before = initial
                return
            await asyncio.sleep(min(POLL_SECONDS, max(0.0, deadline - monotonic())))

    async def sample(self, *, timeout_seconds: float) -> None:
        if not self.before:
            raise RuntimeError("capture the live scale baseline before sampling")
        self.after = await self._snapshot(monotonic() + timeout_seconds)
        self.samples += 1
        self.collateral_seen |= any(
            current[field] != self.before[name][field]
            for name, current in self.after.items() if name != self.outcome.deployment
            for field in COLLATERAL_FIELDS
        )

    @property
    def complete(self) -> bool:
        if not self.after:
            return False
        target = self.outcome.deployment
        before, after = self.before[target], self.after[target]
        return (
            self._ready(after, self.outcome.replicas)
            and after["uid"] == before["uid"]
            and after["generation"] > before["generation"]
        )

    async def settle(self, *, timeout_seconds: float) -> None:
        deadline = monotonic() + timeout_seconds
        while True:
            await self.sample(timeout_seconds=deadline - monotonic())
            target = self.after[self.outcome.deployment]
            if self.complete or target["replicas"] != self.outcome.replicas:
                return
            if deadline - monotonic() <= POLL_SECONDS:
                return
            await asyncio.sleep(POLL_SECONDS)

    async def _snapshot(self, deadline: float) -> dict[str, dict]:
        snapshot = {}
        for name, config in self.workloads.items():
            state = await self._read(self.observer.deployment, name, deadline)
            http_ok = await self._read(self.observer.service_healthy, config["service"], deadline)
            snapshot[name] = {**asdict(state), "http_ok": http_ok}
        return snapshot

    @staticmethod
    async def _read(reader, name: str, deadline: float):
        remaining = max(0.0, deadline - monotonic())
        return await asyncio.wait_for(reader(name, timeout_seconds=remaining), timeout=remaining)

    @staticmethod
    def _ready(state: dict, replicas: int) -> bool:
        return (
            state["replicas"] == state["ready"] == replicas
            and state["observed_generation"] >= state["generation"]
            and state["http_ok"]
        )
