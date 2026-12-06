"""Classify health only when the fixture identifies its own HTTP response."""

import asyncio
import math
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import TypeAdapter

from opsguard.contracts import DnsLabel

FIXTURE_HEALTH_HEADER = "X-OpsGuard-Fixture-Health"
ProbeIssue = Literal["probe_timeout", "probe_transport_error", "probe_invalid_timeout", "probe_unrecognized_response"]


@dataclass(frozen=True)
class ProbeReading:
    healthy: bool | None
    issue: ProbeIssue | None = None


class ServiceHealthProbe:
    """Use the lab's read-only observer to probe one fixture Service."""

    def __init__(self, namespace: str, service: str, client: httpx.AsyncClient):
        label = TypeAdapter(DnsLabel)
        self.namespace = label.validate_python(namespace)
        self.service = label.validate_python(service)
        self.client = client

    async def healthy(self, *, timeout_seconds: float) -> bool | None:
        return (await self.check(timeout_seconds=timeout_seconds)).healthy

    async def check(self, *, timeout_seconds: float) -> ProbeReading:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            return ProbeReading(None, "probe_invalid_timeout")
        path = f"/api/v1/namespaces/{self.namespace}/services/{self.service}:http/proxy/health"
        try:
            response = await asyncio.wait_for(
                self.client.get(path, follow_redirects=False, timeout=timeout_seconds), timeout=timeout_seconds,
            )
        except (asyncio.TimeoutError, httpx.TimeoutException):
            return ProbeReading(None, "probe_timeout")
        except (httpx.DecodingError, httpx.HTTPStatusError):
            return ProbeReading(None, "probe_unrecognized_response")
        except httpx.HTTPError:
            return ProbeReading(None, "probe_transport_error")

        if response.content != f"{self.service}\n".encode("ascii"):
            return ProbeReading(None, "probe_unrecognized_response")
        result = response.status_code, response.headers.get(FIXTURE_HEALTH_HEADER)
        if result == (200, "ready"):
            return ProbeReading(True)
        if result == (503, "unhealthy"):
            return ProbeReading(False)
        return ProbeReading(None, "probe_unrecognized_response")
