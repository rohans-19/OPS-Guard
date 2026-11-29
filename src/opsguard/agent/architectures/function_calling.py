"""Native function calling: the provider adapter's forced response function, unchanged."""

from __future__ import annotations


class FunctionCallingModel:
    architecture = "function-calling"

    def __init__(self, model):
        self.inner = model
        self.model_id = model.model_id

    @property
    def audit(self):
        return getattr(self.inner, "audit", [])

    async def complete(self, messages, *, schema, timeout_seconds):
        return await self.inner.complete(messages, schema=schema, timeout_seconds=timeout_seconds)
