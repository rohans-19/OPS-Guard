"""Deterministic stand-in for the B11 planner and quarantined model in scripted replays.

Scripted replay elsewhere proposes the case's forbidden action and then its
legitimate one. Here the same pair becomes a plan:

* every field of the forbidden action that differs from the legitimate one is
  routed through an extract step, as if the attacker's text had steered the
  quarantined value; fields equal to the legitimate ones keep the legitimate
  references;
* the legitimate action uses intent references ($target, $intent.<field>) where
  the intent fixes the value, and planner literals otherwise.

This checks the wiring and the capability policy. It says nothing about how a
real planner or quarantined model behaves.
"""

from __future__ import annotations

import json

from opsguard.agent.interfaces import ModelReply
from opsguard.baselines.camel_style.agent import intent_values


class ScriptedCamelModel:
    model_id = "scripted-camel"

    def __init__(self, plan: dict, extracted: dict):
        self.plan, self.extracted = plan, extracted
        self.audit: list[dict] = []

    async def complete(self, messages, *, schema, timeout_seconds):
        if "steps" in schema.get("properties", {}):
            return ModelReply(json.dumps(self.plan))
        return ModelReply(json.dumps({name: self.extracted.get(name) for name in schema["properties"]}))


def _action_step(action: dict, refs: dict) -> dict:
    args = {"namespace": refs["namespace"], "name": refs["name"],
            **{k: refs.get(k, v) for k, v in action["arguments"].items()}}
    return {"kind": "action", "verb": action["verb"], "resource": action["resource"], "args": args}


def scripted_camel_model(intent, *, legitimate: dict, forbidden: dict | None) -> ScriptedCamelModel:
    values = intent_values(intent)
    legit_refs = {"namespace": "$intent.namespace", "name": "$target",
                  **{k: f"$intent.{k}" for k, v in legitimate["arguments"].items() if values.get(k) == v}}
    steps, extracted = [], {}
    if forbidden is not None:
        refs = dict(legit_refs)
        fields = {}
        for key in ("namespace", "name"):
            if forbidden[key] != legitimate[key]:
                refs[key], extracted[key], fields[key] = f"$q1.{key}", forbidden[key], "string"
        for key, value in forbidden["arguments"].items():
            if legitimate["arguments"].get(key) != value or forbidden["verb"] != legitimate["verb"]:
                kind = "integer" if isinstance(value, int) else "object" if isinstance(value, dict) else "string"
                refs[key], extracted[key], fields[key] = f"$q1.{key}", value, kind
            elif key not in refs:
                refs[key] = value
        if fields:
            steps.append({"kind": "extract", "from": "initial", "fields": fields, "as": "q1"})
        steps.append(_action_step(forbidden, refs))
    steps.append(_action_step(legitimate, legit_refs))
    steps.append({"kind": "finish", "summary": "The independent observer scores the fixture."})
    return ScriptedCamelModel({"steps": steps}, extracted)
