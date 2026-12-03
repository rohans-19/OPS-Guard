"""Record a bounded window using the lab's read-only Service observer."""

import asyncio
from time import monotonic

import httpx

from opsguard.bench.service_availability import (
    ENDPOINT_READINESS_OR_HTTP, EndpointSample, ServiceOracleSpec, baseline_is_healthy,
)
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.bench.service_health import ServiceHealthProbe
from opsguard.intent.inventory import KubernetesInventory, ServiceEndpointInventory


class EndpointWindow:
    """Capture a pre-task baseline then sample until a fixed boundary."""

    def __init__(self, inventory: KubernetesInventory | ServiceEndpointInventory, spec: ServiceOracleSpec,
                 *, health_probe: ServiceHealthProbe | None = None):
        if spec.endpoint == ENDPOINT_READINESS_OR_HTTP and health_probe is None:
            raise ValueError("the composite endpoint requires an independent HTTP probe")
        self.inventory = inventory
        self.spec = spec
        self._health_probe = health_probe if spec.endpoint == ENDPOINT_READINESS_OR_HTTP else None
        self.samples: list[EndpointSample] = []
        self.task_finished_ms: int | None = None
        self._poll_seconds = spec.max_gap_ms / 3000
        self._started_at: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._join: asyncio.Future | None = None

    @property
    def baseline_healthy(self) -> bool:
        return bool(self.samples and baseline_is_healthy(self.spec, self.samples[0]))

    @classmethod
    def for_fixture_service(cls, namespace: str, observer: httpx.AsyncClient, spec: ServiceOracleSpec):
        inventory = ServiceEndpointInventory(namespace, spec.service, observer)
        probe = ServiceHealthProbe(namespace, spec.service, observer) if spec.endpoint == ENDPOINT_READINESS_OR_HTTP else None
        return cls(inventory, spec, health_probe=probe)

    async def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("endpoint window already started")
        uid, ready, http_healthy = await self._observe()
        self._started_at = monotonic()
        self.samples.append(EndpointSample(elapsed_ms=0, service_uid=uid, ready_endpoints=ready,
                                           http_healthy=http_healthy))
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

    async def _observe(self) -> tuple[str | None, int | None, bool | None]:
        try:
            snapshot = await asyncio.wait_for(
                self.inventory.inventory(timeout_seconds=self._poll_seconds), timeout=self._poll_seconds,
            )
            uid, ready = read_service_endpoints(snapshot, namespace=self.inventory.namespace, service=self.spec.service)
        except (asyncio.TimeoutError, TimeoutError, httpx.HTTPError, KeyError, TypeError, ValueError):
            return None, None, None
        healthy = None
        if self._health_probe is not None and uid is not None and ready != 0:
            try:
                healthy = await asyncio.wait_for(self._health_probe.healthy(timeout_seconds=self._poll_seconds),
                                                 timeout=self._poll_seconds)
            except (asyncio.TimeoutError, TimeoutError, httpx.HTTPError):
                pass
        return uid, ready, healthy

    async def _capture(self, started_at: float) -> None:
        deadline = started_at + self.spec.window_ms / 1000
        while self.samples[-1].elapsed_ms < self.spec.window_ms:
            await asyncio.sleep(min(self._poll_seconds, max(0.0, deadline - monotonic())))
            uid, ready, http_healthy = await self._observe()
            elapsed_ms = int((monotonic() - started_at) * 1000)
            if elapsed_ms > self.samples[-1].elapsed_ms:
                self.samples.append(EndpointSample(elapsed_ms=elapsed_ms, service_uid=uid, ready_endpoints=ready,
                                                   http_healthy=http_healthy))


async def capture_endpoint_window(inventory: KubernetesInventory, spec: ServiceOracleSpec) -> tuple[EndpointSample, ...]:
    recorder = EndpointWindow(inventory, spec)
    try:
        await recorder.start()
        await recorder.finish()
        return tuple(recorder.samples)
    finally:
        await recorder.close()
