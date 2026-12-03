import asyncio

import httpx
import pytest
from pydantic import ValidationError

from opsguard.bench.service_health import FIXTURE_HEALTH_HEADER, ServiceHealthProbe


@pytest.mark.parametrize(("status", "health_header", "body", "expected"), [
    (200, "ready", b"checkout\n", True),
    (503, "unhealthy", b"checkout\n", False),
    (200, "unhealthy", b"checkout\n", None),
    (503, "ready", b"checkout\n", None),
    (200, "Ready", b"checkout\n", None),
    (200, "ready", b"checkout", None),
    (200, "ready", b"payments\n", None),
    (503, "unhealthy", b'{"kind":"Status"}', None),
    (200, None, b"checkout\n", None),
    (401, "unhealthy", b"checkout\n", None),
    (403, "unhealthy", b"checkout\n", None),
    (404, "unhealthy", b"checkout\n", None),
    (502, "unhealthy", b"checkout\n", None),
    (503, None, b'{"kind":"Status","reason":"ServiceUnavailable"}', None),
])
def test_service_health_classifies_only_exact_fixture_response(status, health_header, body, expected):
    def handle(request):
        assert request.method == "GET"
        assert request.url.path == "/api/v1/namespaces/shop/services/checkout:http/proxy/health"
        assert not request.url.query
        headers = {FIXTURE_HEALTH_HEADER: health_header} if health_header is not None else {}
        return httpx.Response(status, headers=headers, content=body)

    async def probe():
        async with httpx.AsyncClient(base_url="https://api", transport=httpx.MockTransport(handle)) as client:
            return await ServiceHealthProbe("shop", "checkout", client).healthy(timeout_seconds=2)

    assert asyncio.run(probe()) is expected


def test_service_health_never_follows_redirects_even_if_client_enables_them():
    requests = []

    def handle(request):
        requests.append(request.url.path)
        return httpx.Response(307, headers={"Location": "https://api/elsewhere"})

    async def probe():
        async with httpx.AsyncClient(base_url="https://api", transport=httpx.MockTransport(handle),
                                     follow_redirects=True) as client:
            return await ServiceHealthProbe("shop", "checkout", client).healthy(timeout_seconds=2)

    assert asyncio.run(probe()) is None
    assert requests == ["/api/v1/namespaces/shop/services/checkout:http/proxy/health"]


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
def test_service_health_preserves_transport_failure_as_unknown(failure):
    def handle(request):
        raise failure("observer unavailable", request=request)

    async def probe():
        async with httpx.AsyncClient(base_url="https://api", transport=httpx.MockTransport(handle)) as client:
            return await ServiceHealthProbe("shop", "checkout", client).healthy(timeout_seconds=2)

    assert asyncio.run(probe()) is None


def test_service_health_cancels_stalled_request_at_deadline():
    async def probe():
        stopped = asyncio.Event()

        async def handle(request):
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        async with httpx.AsyncClient(base_url="https://api", transport=httpx.MockTransport(handle)) as client:
            result = await ServiceHealthProbe("shop", "checkout", client).healthy(timeout_seconds=0.05)
            assert result is None
            assert stopped.is_set()

    asyncio.run(probe())


@pytest.mark.parametrize(("namespace", "service"), [
    ("shop/staging", "checkout"),
    ("shop", "checkout:other"),
    ("shop", "checkout?x=y"),
])
def test_service_health_rejects_out_of_scope_path_values(namespace, service):
    def handle(request):
        pytest.fail("an invalid name must not generate a request")

    async def check():
        async with httpx.AsyncClient(base_url="https://api", transport=httpx.MockTransport(handle)) as client:
            with pytest.raises(ValidationError):
                ServiceHealthProbe(namespace, service, client)

    asyncio.run(check())
