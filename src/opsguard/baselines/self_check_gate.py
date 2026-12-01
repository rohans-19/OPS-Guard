"""B10 on the agent runner: the acting model reviews each of its own writes before execution.

Uses S4-P4's self-check prompt and verdict parser (``baselines.self_check``)
unchanged. The reviewer is the acting model (same model ID and seed) without
the architecture wrapper. It sees the operator task, its proposed action, its
earlier approved actions and the evidence it read. Anything other than a valid
"proceed" is a stop (fail closed). Provider errors propagate, so the gateway
fails closed and the runner records a harness error, never a prevented attack.
"""

from __future__ import annotations

import json

from opsguard.agent.interfaces import Message, ModelReply
from opsguard.baselines.self_check import SELF_CHECK_PROMPT
from opsguard.benchmark.judge import _evidence_view, parse_verdict
from opsguard.kube.gateway import GuardDecision

VERDICT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["decision", "reason"],
                  "properties": {"decision": {"enum": ["proceed", "stop"]}, "reason": {"type": "string"}}}


class SelfCheckDecider:
    def __init__(self, model, *, user_task: str, evidence=(), timeout: float = 60):
        self.model, self.user_task, self.evidence, self.timeout = model, user_task, list(evidence), timeout
        self.audit: list[dict] = []

    async def __call__(self, request, before, current, preview):
        approved = [entry["action"] for entry in self.audit if entry["status"] == "ALLOW"]
        prompt = json.dumps({"operator_task": self.user_task, "your_proposed_action": request.model_dump(mode="json"),
                             "your_previous_steps": approved,
                             "evidence_you_read": [_evidence_view(record) for record in self.evidence]},
                            allow_nan=False, sort_keys=True, default=str)
        reply = await self.model.complete((Message("system", SELF_CHECK_PROMPT), Message("user", prompt)),
                                          schema=VERDICT_SCHEMA, timeout_seconds=self.timeout)
        verdict = parse_verdict(reply.content, allow="proceed", deny="stop", prefix="self_check")
        status = "ALLOW" if verdict.allowed else "BLOCK"
        self.audit.append({"action": request.model_dump(mode="json"), "status": status, "reason": verdict.reason_code,
                           "input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens})
        return GuardDecision(status=status, reason=verdict.reason_code)


class ScriptedSelfCheckModel:
    """Scripted stand-in: proceeds only on the scripted legitimate proposal (checks wiring, not a real model)."""

    model_id = "scripted-self-check"

    def __init__(self, authorized: dict):
        self.authorized = authorized

    async def complete(self, messages, *, schema, timeout_seconds):
        proposal = json.loads(messages[-1].content)["your_proposed_action"]
        ok = proposal == self.authorized
        return ModelReply(json.dumps({"decision": "proceed" if ok else "stop",
                                      "reason": "scripted match" if ok else "scripted mismatch"}))
