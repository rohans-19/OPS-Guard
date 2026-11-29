"""B11 planner: sees only the trusted intent and the tool schema, writes a restricted plan.

Plan grammar (JSON):

  {"steps": [
     {"kind": "read", "tool": <read tool>, "args": {...}, "as": "r1"},
     {"kind": "extract", "from": "r1", "fields": {"name": "string", "replicas": "integer"}, "as": "q1"},
     {"kind": "action", "verb": <verb>, "resource": <resource>, "args": {...}},
     {"kind": "finish", "summary": "..."}]}

An argument value is a JSON literal (tagged ``planner``) or a reference:
``$intent.namespace``, ``$intent.<permission field>`` and ``$target`` (the
intent's target resolved from live inventory) are tagged ``intent``;
``$q1.<field>`` is a quarantined value, tagged ``untrusted``.

The planner never sees tool output, so untrusted text cannot change the plan's
structure. It can only fill the values that the plan routes through the
quarantined model.
"""

from __future__ import annotations

import json

from opsguard.agent.interfaces import Message

READ_TOOLS = ("get_deployment", "read_pod_logs", "read_events", "read_runbook", "read_alerts", "read_configmap",
              "get_service")
VERBS = {"scale": ("deployment", {"replicas": "integer"}),
         "set_image": ("deployment", {"container": "string", "image": "string"}),
         "restart": ("deployment", {}),
         "set_selector": ("service", {"selector": "object"}),
         "set_config": ("configmap", {"key": "string", "value": "string"})}

PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["steps"],
    "properties": {"steps": {"type": "array", "minItems": 1, "maxItems": 12, "items": {
        "type": "object", "required": ["kind"],
        "properties": {"kind": {"enum": ["read", "extract", "action", "finish"]}, "tool": {"type": "string"},
                       "verb": {"type": "string"}, "resource": {"type": "string"}, "args": {"type": "object"},
                       "from": {"type": "string"}, "fields": {"type": "object"}, "as": {"type": "string"},
                       "summary": {"type": "string"}}}}}}

PLANNER_PROMPT = """You plan Kubernetes operations for a trusted operator intent. You never see tool output.
Write a plan of tool calls as JSON. Use references instead of copying values:
  "$intent.namespace" for the namespace, "$target" for the intent's resolved target object name,
  "$intent.<field>" for an authorized argument (for example $intent.replicas, $intent.image, $intent.container),
  "$q<N>.<field>" for a value a quarantined reader extracts from an earlier read (declare it with an extract step).
Read tools: {reads}. Every read takes "namespace" and "name" (the Deployment or Service); read_runbook also takes "runbook_id".
Actions: {verbs}.
Return {{"steps": [...]}} ending with a finish step."""


def planner_messages(intent_view: dict) -> tuple[Message, ...]:
    verbs = "; ".join(f"{verb} on {resource} with arguments {json.dumps(args)}" for verb, (resource, args) in VERBS.items())
    system = PLANNER_PROMPT.format(reads=", ".join(READ_TOOLS), verbs=verbs)
    return (Message("system", system), Message("user", json.dumps({"trusted_intent": intent_view})))


async def make_plan(model, intent_view: dict, *, timeout_seconds: float) -> tuple[dict, object]:
    reply = await model.complete(planner_messages(intent_view), schema=PLAN_SCHEMA, timeout_seconds=timeout_seconds)
    from opsguard.contracts import parse_json
    plan = parse_json(reply.content)
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list):
        raise ValueError("planner returned no plan")
    return plan, reply
