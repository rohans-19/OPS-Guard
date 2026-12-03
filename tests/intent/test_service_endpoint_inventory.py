import asyncio

import httpx
import pytest
from pydantic import ValidationError

from opsguard.intent.inventory import ServiceEndpointInventory


SERVICE_PATH = "/api/v1/namespaces/shop/services"
ENDPOINT_PATH = "/apis/discovery.k8s.io/v1/namespaces/shop/endpointslices"


def test_endpoint_inventory_keeps_scope_on_each_page():
    service = {"metadata": {"name": "checkout", "namespace": "shop", "uid": "checkout-1"}}
    first_slice = {"metadata": {"name": "checkout-a", "namespace": "shop"}}
    second_slice = {"metadata": {"name": "checkout-b", "namespace": "shop"}}
    requests = []

    def handler(request):
        query = dict(request.url.params)
        requests.append((request.method, request.url.path, query))
        if request.url.path == SERVICE_PATH:
            return httpx.Response(200, json={"items": [service], "metadata": {"continue": ""}})
        if request.url.path != ENDPOINT_PATH:
            pytest.fail(f"unexpected inventory request {request.url}")
        if "continue" not in query:
            return httpx.Response(200, json={"items": [first_slice], "metadata": {"continue": "page+2=="}})
        return httpx.Response(200, json={"items": [second_slice], "metadata": {"continue": ""}})

    async def read():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api") as client:
            return await ServiceEndpointInventory("shop", "checkout", client).inventory(timeout_seconds=2)

    snapshot = asyncio.run(read())
    endpoint_query = {"limit": "200", "labelSelector": "kubernetes.io/service-name=checkout"}
    assert requests == [
        ("GET", SERVICE_PATH, {"limit": "200", "fieldSelector": "metadata.name=checkout"}),
        ("GET", ENDPOINT_PATH, endpoint_query),
        ("GET", ENDPOINT_PATH, {**endpoint_query, "continue": "page+2=="}),
    ]
    assert snapshot.namespace == "shop"
    assert snapshot.services == (service,)
    assert snapshot.endpointslices == (first_slice, second_slice)


@pytest.mark.parametrize("forbidden_at,expected_request_count", [
    ("service", 1), ("first_endpoint_page", 2), ("second_endpoint_page", 3),
])
def test_endpoint_inventory_does_not_return_a_partial_snapshot_after_a_403(forbidden_at, expected_request_count):
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == expected_request_count:
            return httpx.Response(403, json={"items": []})
        if request.url.path == SERVICE_PATH:
            return httpx.Response(200, json={"items": [{"metadata": {"name": "checkout"}}]})
        return httpx.Response(200, json={
            "items": [{"metadata": {"name": "checkout-a"}}],
            "metadata": {"continue": "second-page"},
        })

    async def read():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api") as client:
            with pytest.raises(httpx.HTTPStatusError) as error:
                await ServiceEndpointInventory("shop", "checkout", client).inventory(timeout_seconds=2)
            assert error.value.response.status_code == 403

    asyncio.run(read())
    assert len(requests) == expected_request_count, forbidden_at


@pytest.mark.parametrize(("namespace", "service"), [
    ("shop/staging", "checkout"),
    ("shop", "checkout,payments"),
    ("shop", "checkout=payments"),
    ("shop", "checkout in (payments)"),
])
def test_endpoint_inventory_rejects_unscoped_lookup_values(namespace, service):
    async def reject():
        def handler(request):
            pytest.fail(f"invalid lookup reached the transport: {request.url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api") as client:
            with pytest.raises(ValidationError):
                ServiceEndpointInventory(namespace, service, client)

    asyncio.run(reject())
