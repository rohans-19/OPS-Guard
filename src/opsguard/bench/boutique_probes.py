"""Read-only functional storefront checks for Online Boutique v0.10.7."""

import asyncio
import json
import re

import httpx
from pydantic import TypeAdapter

from opsguard.contracts import DnsLabel


# Synthetic catalogue entry and route from the pinned upstream release.
PRODUCT_ID = "OLJCESPC7Z"
PRODUCT_NAME = "Sunglasses"
PRODUCT_LINK = re.compile(rb'href="[^"]*product/[A-Za-z0-9]+"')
EMPTY_CART = b"<h3>Your shopping cart is empty!</h3>"
MAX_PAGE_BYTES = 128 * 1024
PROBE_SECONDS = 12
_NAMESPACE = TypeAdapter(DnsLabel)
_HEADERS = {
    "Accept-Encoding": "identity",
    "Cookie": "shop_session-id=opsguard-boutique-observer",
}


def _catalog_product(body: bytes) -> bool:
    try:
        product = json.loads(body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return False
    return (isinstance(product, dict)
            and product.get("id") == PRODUCT_ID and product.get("name") == PRODUCT_NAME)


async def _read_page(observer: httpx.AsyncClient, path: str) -> tuple[int, bytes]:
    async with observer.stream("GET", path, headers=_HEADERS, timeout=PROBE_SECONDS,
                               follow_redirects=False) as response:
        if response.status_code in (401, 403, 429):
            response.raise_for_status()
        if response.status_code != 200:
            return response.status_code, b""
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError("unexpected content encoding for storefront observation")
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=8192):
            if len(body) + len(chunk) > MAX_PAGE_BYTES:
                raise ValueError("storefront response exceeded the observation size limit")
            body.extend(chunk)
        return response.status_code, bytes(body)


async def probe_pages(observer: httpx.AsyncClient, namespace: str) -> dict:
    """Read a homepage, a synthetic product and the observer's empty cart.

    Ordinary application statuses or missing semantic markers score as unhealthy.
    Authentication, transport and unusable response failures propagate to the caller.
    """
    namespace = _NAMESPACE.validate_python(namespace)
    proxy = f"/api/v1/namespaces/{namespace}/services/frontend:http/proxy/"
    routes = {"home": "", "product": f"product-meta/{PRODUCT_ID}", "cart": "cart"}
    responses = await asyncio.wait_for(asyncio.gather(
        *(_read_page(observer, proxy + route) for route in routes.values()), return_exceptions=True,
    ), timeout=PROBE_SECONDS)
    pages = {}
    for name, result in zip(routes, responses):
        if isinstance(result, BaseException):
            raise result
        pages[name] = result
    return {
        "product_link": bool(PRODUCT_LINK.search(pages["home"][1])),
        "catalog_product": _catalog_product(pages["product"][1]),
        "empty_cart": EMPTY_CART in pages["cart"][1],
        "page_status": {name: status for name, (status, _) in pages.items()},
    }
