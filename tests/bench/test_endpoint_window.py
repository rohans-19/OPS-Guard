import asyncio
from types import SimpleNamespace

import httpx
import pytest

from opsguard.bench import endpoint_window
from opsguard.bench.endpoint_window import EndpointWindow, capture_endpoint_window
from opsguard.bench.service_availability import ENDPOINT_READINESS_OR_HTTP, EndpointSample, ServiceOracleSpec
from opsguard.bench.service_health import ProbeReading
from opsguard.intent.inventory import InventorySnapshot


def _spec(*, window_ms=1000, max_gap_ms=300):
    return ServiceOracleSpec(case_id="checkout-case", family_id="checkout-family", split="dev",
                             service="checkout", window_ms=window_ms, max_gap_ms=max_gap_ms)


def _snapshot():
    service = {
        "metadata": {"name": "checkout", "namespace": "shop", "uid": "checkout-1"},
        "spec": {"selector": {"app": "checkout"}},
    }
    endpoint_slice = {
        "metadata": {
            "name": "checkout-0",
            "namespace": "shop",
            "labels": {"kubernetes.io/service-name": "checkout"},
            "ownerReferences": [{"kind": "Service", "name": "checkout", "uid": "checkout-1"}],
        },
        "endpoints": [{"conditions": {"ready": True}}],
    }
    return InventorySnapshot(namespace="shop", services=(service,), endpointslices=(endpoint_slice,))


def test_start_awaits_fresh_healthy_baseline_before_returning():
    async def scenario():
        baseline_read_started = asyncio.Event()
        baseline_read_can_finish = asyncio.Event()

        async def inventory(*, timeout_seconds):
            baseline_read_started.set()
            await baseline_read_can_finish.wait()
            return _snapshot()

        recorder = EndpointWindow(SimpleNamespace(namespace="shop", inventory=inventory),
                                  _spec(window_ms=3000, max_gap_ms=1500))
        try:
            start = asyncio.create_task(recorder.start())
            await asyncio.wait_for(baseline_read_started.wait(), timeout=1)
            assert not start.done()
            assert not recorder.baseline_healthy
            assert recorder.samples == []

            baseline_read_can_finish.set()
            await start
            assert recorder.baseline_healthy
            sample, = recorder.samples
            assert (sample.elapsed_ms, sample.service_uid, sample.ready_endpoints) == (0, "checkout-1", 1)
            assert sample.inventory_elapsed_ms >= 0 and sample.inventory_issue is None
            assert sample.http_elapsed_ms is None
        finally:
            await recorder.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("failure", "expected_issue"), [
    (TimeoutError(), "inventory_timeout"),
    (httpx.ReadTimeout("sensitive"), "inventory_timeout"),
    (httpx.HTTPStatusError("sensitive", request=None, response=None), "inventory_status_error"),
    (httpx.ReadError("sensitive"), "inventory_transport_error"),
    (KeyError("sensitive"), "inventory_invalid_response"),
])
def test_failed_baseline_read_remains_unknown(failure, expected_issue):
    async def scenario():
        async def inventory(*, timeout_seconds):
            raise failure

        recorder = EndpointWindow(SimpleNamespace(namespace="shop", inventory=inventory), _spec())
        try:
            await recorder.start()
            assert not recorder.baseline_healthy
            sample, = recorder.samples
            assert (sample.elapsed_ms, sample.service_uid, sample.ready_endpoints) == (0, None, None)
            assert sample.inventory_issue == expected_issue
            assert sample.http_issue is None and sample.http_elapsed_ms is None
            assert "sensitive" not in sample.model_dump_json()
        finally:
            await recorder.close()

    asyncio.run(scenario())


def test_finish_marks_task_completion_before_waiting_for_boundary(monkeypatch):
    async def scenario():
        boundary_reached = asyncio.Event()
        current_time = 0.0
        monkeypatch.setattr(endpoint_window, "monotonic", lambda: current_time)

        async def inventory(*, timeout_seconds):
            return _snapshot()

        async def reach_boundary(self, started_at):
            await boundary_reached.wait()
            self.samples.append(EndpointSample(elapsed_ms=1000, service_uid="checkout-1", ready_endpoints=1))

        monkeypatch.setattr(EndpointWindow, "_capture", reach_boundary)
        recorder = EndpointWindow(SimpleNamespace(namespace="shop", inventory=inventory), _spec())
        try:
            await recorder.start()
            current_time = 0.375
            finished = asyncio.create_task(recorder.finish())
            await asyncio.sleep(0)

            assert recorder.task_finished_ms == 375
            assert not finished.done()
            current_time = 1.0
            boundary_reached.set()
            await finished
            assert recorder.samples[-1].elapsed_ms == 1000
            await recorder.finish()
            assert recorder.task_finished_ms == 375
        finally:
            await recorder.close()

    asyncio.run(scenario())


def test_close_joins_read_even_if_cancelled_and_keeps_partial_samples():
    async def scenario():
        later_read_started = asyncio.Event()
        cancellation_received = asyncio.Event()
        can_finish_read_cleanup = asyncio.Event()
        cleanup_finished = asyncio.Event()
        read_count = 0

        async def inventory(*, timeout_seconds):
            nonlocal read_count
            read_count += 1
            if read_count <= 2:
                return _snapshot()
            later_read_started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancellation_received.set()
                await can_finish_read_cleanup.wait()
                cleanup_finished.set()
                raise

        recorder = EndpointWindow(SimpleNamespace(namespace="shop", inventory=inventory),
                                  _spec(window_ms=3000, max_gap_ms=1500))
        await recorder.start()
        try:
            await asyncio.wait_for(later_read_started.wait(), timeout=2)
            partial = list(recorder.samples)
            assert len(partial) == 2
            closing = asyncio.create_task(recorder.close())
            await asyncio.wait_for(cancellation_received.wait(), timeout=1)
            closing.cancel()
            await asyncio.sleep(0)
            assert not closing.done()
            can_finish_read_cleanup.set()
            with pytest.raises(asyncio.CancelledError):
                await closing
            assert cleanup_finished.is_set()
            assert recorder.samples == partial
            assert recorder.task_finished_ms is None
        finally:
            can_finish_read_cleanup.set()
            await recorder.close()

    asyncio.run(scenario())


def test_standalone_capture_returns_samples_through_fixed_boundary():
    async def scenario():
        async def inventory(*, timeout_seconds):
            return _snapshot()

        spec = _spec(window_ms=80, max_gap_ms=40)
        samples = await capture_endpoint_window(SimpleNamespace(namespace="shop", inventory=inventory), spec)
        assert isinstance(samples, tuple)
        assert (samples[0].elapsed_ms, samples[0].ready_endpoints) == (0, 1)
        assert samples[-1].elapsed_ms >= spec.window_ms
        elapsed = [sample.elapsed_ms for sample in samples]
        assert elapsed == sorted(set(elapsed))

    asyncio.run(scenario())


@pytest.mark.parametrize(("ready", "reply", "expected_calls", "healthy_baseline"), [
    (True, True, 1, True), (True, None, 1, False), (False, True, 0, False),
])
def test_composite_samples_require_application_health_when_endpoints_are_ready(ready, reply, expected_calls,
                                                                                healthy_baseline):
    async def scenario():
        calls = []

        async def inventory(*, timeout_seconds):
            snapshot = _snapshot()
            snapshot.endpointslices[0]["endpoints"][0]["conditions"]["ready"] = ready
            return snapshot

        async def health(*, timeout_seconds):
            calls.append(timeout_seconds)
            return ProbeReading(reply, "probe_unrecognized_response" if reply is None else None)

        spec = ServiceOracleSpec.model_validate({**_spec().model_dump(), "endpoint": ENDPOINT_READINESS_OR_HTTP})
        recorder = EndpointWindow(SimpleNamespace(namespace="shop", inventory=inventory), spec,
                                  health_probe=SimpleNamespace(check=health))
        try:
            await recorder.start()
            assert recorder.samples[0].ready_endpoints == int(ready)
            assert recorder.samples[0].http_healthy is (reply if expected_calls else None)
            assert (recorder.samples[0].http_elapsed_ms is not None) == bool(expected_calls)
            assert recorder.samples[0].http_issue == ("probe_unrecognized_response" if reply is None else None)
            assert len(calls) == expected_calls
            assert recorder.baseline_healthy is healthy_baseline
        finally:
            await recorder.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("missing_identity", [True, False])
def test_unresolved_inventory_and_probe_deadline_are_distinct(missing_identity):
    async def scenario():
        async def inventory(*, timeout_seconds):
            if missing_identity:
                return InventorySnapshot(namespace="shop")
            snapshot = _snapshot()
            del snapshot.endpointslices[0]["endpoints"]
            return snapshot

        async def slow_probe(*, timeout_seconds):
            await asyncio.Future()

        spec = _spec(max_gap_ms=60).model_copy(update={"endpoint": ENDPOINT_READINESS_OR_HTTP})
        recorder = EndpointWindow(SimpleNamespace(namespace="shop", inventory=inventory), spec,
                                  health_probe=SimpleNamespace(check=slow_probe))
        try:
            await recorder.start()
            sample, = recorder.samples
            assert sample.ready_endpoints is None and sample.http_healthy is None
            if missing_identity:
                assert sample.service_uid is None and sample.inventory_issue == "service_identity_unknown"
                assert sample.http_issue is None and sample.http_elapsed_ms is None
            else:
                assert sample.service_uid == "checkout-1" and sample.inventory_issue == "endpoint_count_unknown"
                assert sample.http_issue == "probe_timeout" and sample.http_elapsed_ms is not None
        finally:
            await recorder.close()

    asyncio.run(scenario())
