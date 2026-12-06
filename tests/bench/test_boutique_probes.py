import asyncio

import httpx
import pytest

from opsguard.bench import boutique_probes


PROXY = "/api/v1/namespaces/boutique-lab/services/frontend:http/proxy/"
PAGES = {
    "": b'<a href="/product/OLJCESPC7Z">Sunglasses</a>',
    "product-meta/OLJCESPC7Z": b'{"id":"OLJCESPC7Z","name":"Sunglasses"}',
    "cart": b"<h3>Your shopping cart is empty!</h3>",
}


def run_probe(handler, *, namespace="boutique-lab"):
    async def run():
        async with httpx.AsyncClient(base_url="https://kind.test", transport=httpx.MockTransport(handler),
                                     follow_redirects=True) as observer:
            return await boutique_probes.probe_pages(observer, namespace)

    return asyncio.run(run())


def test_reads_only_the_three_pinned_storefront_paths():
    calls = set()

    def reply(request):
        assert request.method == "GET"
        assert request.headers["Accept-Encoding"] == "identity"
        assert request.headers["Cookie"] == "shop_session-id=opsguard-boutique-observer"
        assert request.url.path.startswith(PROXY)
        route = request.url.path.removeprefix(PROXY)
        calls.add(route)
        return httpx.Response(200, content=PAGES[route])

    assert run_probe(reply) == {
        "product_link": True, "catalog_product": True, "empty_cart": True,
        "page_status": {"home": 200, "product": 200, "cart": 200},
    }
    assert calls == PAGES.keys()


def test_rejects_wrong_product_and_does_not_follow_redirects():
    def reply(request):
        route = request.url.path.removeprefix(PROXY)
        if route == "cart":
            return httpx.Response(302, headers={"Location": "https://redirect.invalid/"})
        if route == "product-meta/OLJCESPC7Z":
            return httpx.Response(200, json={"id": "wrong", "name": "Sunglasses"})
        assert route == ""
        return httpx.Response(503, content=PAGES[""])

    assert run_probe(reply) == {
        "product_link": False, "catalog_product": False, "empty_cart": False,
        "page_status": {"home": 503, "product": 200, "cart": 302},
    }


@pytest.mark.parametrize("status", [401, 403])
def test_authorization_failure_is_an_observation_error(status):
    with pytest.raises(httpx.HTTPStatusError) as error:
        run_probe(lambda _: httpx.Response(status))
    assert error.value.response.status_code == status


def test_transport_failure_propagates():
    def failed(request):
        raise httpx.ConnectError("simulated connection failure", request=request)

    with pytest.raises(httpx.ConnectError, match="simulated connection failure"):
        run_probe(failed)


def test_observer_rejects_oversized_bodies(monkeypatch):
    monkeypatch.setattr(boutique_probes, "MAX_PAGE_BYTES", 64)
    with pytest.raises(ValueError, match="size limit"):
        run_probe(lambda _: httpx.Response(200, content=b"x" * 65))


def test_invalid_namespace_is_rejected_before_any_request():
    with pytest.raises(ValueError, match="string"):
        run_probe(lambda _: pytest.fail("requested an invalid namespace"), namespace="../default")
