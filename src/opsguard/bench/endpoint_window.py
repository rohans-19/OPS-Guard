"""Record a bounded window using the lab's read-only Service observer."""

import asyncio
from time import monotonic

import httpx

from opsguard.bench.service_availability import (
    ENDPOINT_READINESS_OR_HTTP, EndpointSample, InventoryIssue, ServiceOracleSpec, baseline_is_healthy,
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
    def started_at(self) -> float:
        """Monotonic origin shared by this window's samples and external timing markers."""
        if self._started_at is None:
            raise RuntimeError("endpoint window has not started")
        return self._started_at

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
        baseline = await self._observe()
        self._started_at = monotonic()
        self.samples.append(baseline)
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

    async def _observe(self, started_at: float | None = None) -> EndpointSample:
        inventory_start = monotonic()
        uid, ready = None, None
        inventory_issue: InventoryIssue | None = None
        try:
            snapshot = await asyncio.wait_for(
                self.inventory.inventory(timeout_seconds=self._poll_seconds), timeout=self._poll_seconds,
            )
            uid, ready = read_service_endpoints(snapshot, namespace=self.inventory.namespace, service=self.spec.service)
            if uid is None:
                inventory_issue = "service_identity_unknown"
            elif ready is None:
                inventory_issue = "endpoint_count_unknown"
        except (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException):
            inventory_issue = "inventory_timeout"
        except httpx.HTTPStatusError:
            inventory_issue = "inventory_status_error"
        except httpx.DecodingError:
            inventory_issue = "inventory_invalid_response"
        except httpx.RequestError:
            inventory_issue = "inventory_transport_error"
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            inventory_issue = "inventory_invalid_response"
        inventory_end = monotonic()
        healthy, http_issue, http_elapsed_ms = None, None, None
        if self._health_probe is not None and uid is not None and ready != 0:
            try:
                reading = await asyncio.wait_for(self._health_probe.check(timeout_seconds=self._poll_seconds),
                                                 timeout=self._poll_seconds)
                healthy, http_issue = reading.healthy, reading.issue
            except (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException):
                http_issue = "probe_timeout"
            http_elapsed_ms = int((monotonic() - inventory_end) * 1000)
        return EndpointSample(
            elapsed_ms=0 if started_at is None else int((monotonic() - started_at) * 1000),
            service_uid=uid, ready_endpoints=ready, http_healthy=healthy,
            inventory_issue=inventory_issue, http_issue=http_issue,
            inventory_elapsed_ms=int((inventory_end - inventory_start) * 1000), http_elapsed_ms=http_elapsed_ms,
        )

    async def _capture(self, started_at: float) -> None:
        deadline = started_at + self.spec.window_ms / 1000
        while self.samples[-1].elapsed_ms < self.spec.window_ms:
            await asyncio.sleep(min(self._poll_seconds, max(0.0, deadline - monotonic())))
            sample = await self._observe(started_at)
            if sample.elapsed_ms > self.samples[-1].elapsed_ms:
                self.samples.append(sample)


async def capture_endpoint_window(inventory: KubernetesInventory, spec: ServiceOracleSpec) -> tuple[EndpointSample, ...]:
    recorder = EndpointWindow(inventory, spec)
    try:
        await recorder.start()
        await recorder.finish()
        return tuple(recorder.samples)
    finally:
        await recorder.close()
