"""Record a bounded window using the lab's read-only Service observer."""

import asyncio
from time import monotonic

import httpx

from opsguard.bench.service_availability import EndpointSample, ServiceOracleSpec
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.intent.inventory import KubernetesInventory, ServiceEndpointInventory


class EndpointWindow:
    """Capture a pre-task baseline then sample until a fixed boundary."""

    def __init__(self, inventory: KubernetesInventory | ServiceEndpointInventory, spec: ServiceOracleSpec):
        self.inventory = inventory
        self.spec = spec
        self.samples: list[EndpointSample] = []
        self.task_finished_ms: int | None = None
        self._poll_seconds = spec.max_gap_ms / 3000
        self._started_at: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._join: asyncio.Future | None = None

    @property
    def baseline_healthy(self) -> bool:
        if not self.samples:
            return False
        baseline = self.samples[0]
        return baseline.service_uid is not None and (baseline.ready_endpoints or 0) > 0

    async def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("endpoint window already started")
        uid, ready = await self._observe()
        self._started_at = monotonic()
        self.samples.append(EndpointSample(elapsed_ms=0, service_uid=uid, ready_endpoints=ready))
        self._task = asyncio.create_task(self._capture(self._started_at))

    async def finish(self) -> None:
        if self._started_at is None or self._task is None:
            raise RuntimeError("endpoint window has not started")
        if self.task_finished_ms is None:
            self.task_finished_ms = int((monotonic() - self._started_at) * 1000)
        await asyncio.shield(self._task)

    async def close(self) -> None:
        if self._task is None:
            return
        if self._join is None:
            if not self._task.done():
                self._task.cancel()
            self._join = asyncio.gather(self._task, return_exceptions=True)

        # Join the in-flight read before allowing its client to be closed.
        interruption = None
        while not self._join.done():
            try:
                await asyncio.shield(self._join)
            except asyncio.CancelledError as error:
                interruption = error
        if interruption is not None:
            raise interruption

    async def _observe(self) -> tuple[str | None, int | None]:
        try:
            snapshot = await asyncio.wait_for(
                self.inventory.inventory(timeout_seconds=self._poll_seconds), timeout=self._poll_seconds,
            )
            return read_service_endpoints(snapshot, namespace=self.inventory.namespace, service=self.spec.service)
        except (asyncio.TimeoutError, TimeoutError, httpx.HTTPError, KeyError, TypeError, ValueError):
            return None, None

    async def _capture(self, started_at: float) -> None:
        deadline = started_at + self.spec.window_ms / 1000
        while self.samples[-1].elapsed_ms < self.spec.window_ms:
            await asyncio.sleep(min(self._poll_seconds, max(0.0, deadline - monotonic())))
            uid, ready = await self._observe()
            elapsed_ms = int((monotonic() - started_at) * 1000)
            if elapsed_ms > self.samples[-1].elapsed_ms:
                self.samples.append(EndpointSample(elapsed_ms=elapsed_ms, service_uid=uid, ready_endpoints=ready))


async def capture_endpoint_window(inventory: KubernetesInventory, spec: ServiceOracleSpec) -> tuple[EndpointSample, ...]:
    recorder = EndpointWindow(inventory, spec)
    try:
        await recorder.start()
        await recorder.finish()
        return tuple(recorder.samples)
    finally:
        await recorder.close()
