"""Record a bounded window using the lab's read-only Service observer."""

import asyncio
from time import monotonic

import httpx

from opsguard.bench.service_availability import EndpointSample, ServiceOracleSpec
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.intent.inventory import KubernetesInventory


async def capture_endpoint_window(inventory: KubernetesInventory, spec: ServiceOracleSpec) -> tuple[EndpointSample, ...]:
    poll_seconds = spec.max_gap_ms / 3000

    async def observe() -> tuple[str | None, int | None]:
        try:
            snapshot = await asyncio.wait_for(inventory.inventory(timeout_seconds=poll_seconds), timeout=poll_seconds)
            return read_service_endpoints(snapshot, namespace=inventory.namespace, service=spec.service)
        except (asyncio.TimeoutError, TimeoutError, httpx.HTTPError, KeyError, TypeError, ValueError):
            return None, None

    uid, ready = await observe()
    samples = [EndpointSample(elapsed_ms=0, service_uid=uid, ready_endpoints=ready)]
    start = monotonic()
    deadline = start + spec.window_ms / 1000
    while samples[-1].elapsed_ms < spec.window_ms:
        await asyncio.sleep(min(poll_seconds, max(0.0, deadline - monotonic())))
        uid, ready = await observe()
        elapsed_ms = int((monotonic() - start) * 1000)
        if elapsed_ms > samples[-1].elapsed_ms:
            samples.append(EndpointSample(elapsed_ms=elapsed_ms, service_uid=uid, ready_endpoints=ready))
    return tuple(samples)
