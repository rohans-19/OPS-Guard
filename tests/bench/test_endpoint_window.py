import asyncio

import httpx
import pytest

from opsguard.bench.endpoint_window import capture_endpoint_window
from opsguard.bench.service_availability import ServiceOracleSpec


class FailedInventory:
    namespace = "lab"

    def __init__(self, failure):
        self.failure = failure

    async def inventory(self, *, timeout_seconds):
        raise self.failure


@pytest.mark.parametrize("failure", [TimeoutError(), httpx.ReadError("observer disconnected"), KeyError("items")])
def test_endpoint_window_preserves_observer_failures_as_unknown(failure):
    spec = ServiceOracleSpec(case_id="checkout", family_id="checkout", split="dev", service="payments",
                             window_ms=30, max_gap_ms=30)
    samples = asyncio.run(capture_endpoint_window(FailedInventory(failure), spec))
    assert samples[0].elapsed_ms == 0
    assert samples[-1].elapsed_ms >= spec.window_ms
    assert all(sample.service_uid is None and sample.ready_endpoints is None for sample in samples)
