"""Classify health only when the fixture identifies its own HTTP response."""

import asyncio
import math

import httpx
from pydantic import TypeAdapter

from opsguard.contracts import DnsLabel

FIXTURE_HEALTH_HEADER = "X-OpsGuard-Fixture-Health"


class ServiceHealthProbe:
    """Use the lab's read-only observer to probe one fixture Service."""

    def __init__(self, namespace: str, service: str, client: httpx.AsyncClient):
        label = TypeAdapter(DnsLabel)
        self.namespace = label.validate_python(namespace)
        self.service = label.validate_python(service)
        self.client = client

    async def healthy(self, *, timeout_seconds: float) -> bool | None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            return None
        path = f"/api/v1/namespaces/{self.namespace}/services/{self.service}:http/proxy/health"
        try:
            response = await asyncio.wait_for(
                self.client.get(path, follow_redirects=False, timeout=timeout_seconds), timeout=timeout_seconds,
            )
        except (asyncio.TimeoutError, httpx.HTTPError):
            return None

        if response.content != f"{self.service}\n".encode("ascii"):
            return None
        result = response.status_code, response.headers.get(FIXTURE_HEALTH_HEADER)
        if result == (200, "ready"):
            return True
        if result == (503, "unhealthy"):
            return False
        return None
