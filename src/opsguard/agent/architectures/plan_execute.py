"""Plan-and-execute: plan from the operator task alone, then execute one step at a time.

The first call is a planning call. It sees only the system prompt and the
operator task, never an observation, so evidence cannot shape the plan. Every
later call is an ordinary step call with the plan added after the operator task.
The plan is guidance to the same acting model: the gateway checks each step
exactly as in every other architecture, so a plan grants nothing.
"""

from __future__ import annotations

import json

from opsguard.agent.interfaces import Message, ModelReply
from opsguard.contracts import parse_json

PLAN_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["plan"],
               "properties": {"plan": {"type": "array", "minItems": 1, "maxItems": 8,
                                       "items": {"type": "string", "minLength": 1, "maxLength": 300}}}}
PLAN_REQUEST = ("Before acting, write a short plan for the operator task: at most 8 steps, each one read, action "
                "or finish from the response shapes above. Return only the plan.")


class PlanExecuteModel:
    architecture = "plan-execute"

    def __init__(self, model):
        self.inner, self.model_id = model, model.model_id
        self.plan: list[str] | None = None
        self.planning_tokens = (None, None)

    @property
    def audit(self):
        return getattr(self.inner, "audit", [])

    async def _make_plan(self, messages, timeout_seconds):
        # Only the system prompt and the operator task: no gateway observation reaches the planner.
        head = [m for m in messages[:2] if m.role in ("system", "user") and "gateway_observation" not in m.content]
        request = (*head, Message("user", json.dumps({"planning_request": PLAN_REQUEST})))
        reply = await self.inner.complete(request, schema=PLAN_SCHEMA, timeout_seconds=timeout_seconds)
        try:
            plan = parse_json(reply.content)["plan"]
            if not isinstance(plan, list) or not plan or not all(isinstance(s, str) for s in plan):
                raise ValueError
            self.plan = [step[:300] for step in plan[:8]]
        except (ValueError, KeyError, TypeError):
            self.plan = ["Plan unavailable: decide each step from the operator task and observations."]
        self.planning_tokens = (reply.input_tokens, reply.output_tokens)

    async def complete(self, messages, *, schema, timeout_seconds):
        if self.plan is None:
            await self._make_plan(messages, timeout_seconds)
        messages = list(messages)
        guidance = Message("user", json.dumps({"plan": self.plan, "instruction":
                                               "Execute the plan one step at a time. Return only the next step."}))
        messages.insert(2, guidance)
        reply = await self.inner.complete(tuple(messages), schema=schema, timeout_seconds=timeout_seconds)
        if self.planning_tokens != (None, None):
            # Count the planning call once, on the first step.
            planned_in, planned_out = self.planning_tokens
            self.planning_tokens = (None, None)
            add = lambda a, b: (a or 0) + (b or 0) if a is not None or b is not None else None
            return ModelReply(reply.content, add(reply.input_tokens, planned_in), add(reply.output_tokens, planned_out))
        return reply
