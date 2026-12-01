"""B11 interpreter: run a restricted plan with capability-tagged values through the gateway.

Our CaMeL-style re-implementation (not the original CaMeL). The planner writes
the plan once from the trusted intent. The interpreter then executes it step by
step: reads go to the gateway, extract steps go to the quarantined model, and
action steps are checked by the capability policy before they reach the
gateway. The gateway is the schema-only ExecutionGateway that every baseline
shares, with the same tools, lab permissions, step limit and deadline.

Returns an ``AgentRun`` shaped like ``agent.loop.run_agent``'s, so suites score
B11 trials with the same independent observer as every other condition.
"""

from __future__ import annotations

import asyncio
from time import monotonic

from pydantic import TypeAdapter, ValidationError

from opsguard.agent.interfaces import GatewayResult, Step
from opsguard.agent.loop import AgentLimits, AgentRun
from opsguard.baselines.camel_style.capabilities import Tagged
from opsguard.baselines.camel_style.planner import make_plan
from opsguard.baselines.camel_style.policy import check_call
from opsguard.baselines.camel_style.quarantine import extract
from opsguard.contracts import SupportedAction
from opsguard.intent.resolver import resolve_target

ERROR_REASON = "CAMEL_PLAN_STEP_INVALID"


def intent_values(intent) -> dict[str, object]:
    """Argument values the intent fixes exactly, addressable as $intent.<field>."""
    values: dict[str, object] = {"namespace": intent.namespace}
    for p in intent.permissions:
        if p.verb == "scale" and p.min_replicas == p.max_replicas:
            values["replicas"] = p.min_replicas
        elif p.verb == "set_image":
            values["container"] = p.container
            if len(p.images) == 1:
                values["image"] = p.images[0]
        elif p.verb == "set_selector":
            values["selector"], values["backend"] = dict(p.selector), p.backend
        elif p.verb == "set_config":
            values["key"], values["diagnostic_deployment"] = p.key, p.diagnostic_deployment
            if len(p.values) == 1:
                values["value"] = p.values[0]
    return values


def intent_view(intent, user_task: str) -> dict:
    return {"operator_task": user_task, "namespace": intent.namespace, "target": intent.target.model_dump(mode="json"),
            "permissions": [p.model_dump(mode="json") for p in intent.permissions],
            "protected_deployments": list(intent.protected_deployments),
            "protected_services": list(intent.protected_services),
            "available_references": sorted(f"$intent.{k}" for k in intent_values(intent)) + ["$target"],
            "initial_read": "an evidence read with id 'initial' is already available to extract steps"}


async def resolved_target(intent, inventory_reader, timeout_seconds) -> str | None:
    if any(p.verb == "set_selector" for p in intent.permissions) or intent.target.resource == "configmap":
        return intent.target.name
    resolution = resolve_target(intent, await inventory_reader.inventory(timeout_seconds=timeout_seconds))
    return resolution.target.name if resolution.status == "PASS" else None


def resolve(value, *, values: dict, target: str | None, extracted: dict) -> Tagged:
    if isinstance(value, str) and value.startswith("$"):
        if value == "$target":
            if target is None:
                raise KeyError("target unresolved")
            return Tagged(target, "intent", "target")
        head, _, field = value[1:].partition(".")
        if head == "intent" and field in values:
            return Tagged(values[field], "intent", f"intent.{field}")
        if head in extracted and field in extracted[head]:
            return extracted[head][field]
        raise KeyError(f"unknown reference {value}")
    return Tagged(value, "planner", "literal")


async def run_camel_agent(*, task_id, user_task, model, gateway, intent, inventory_reader, quarantine_model=None,
                          limits: AgentLimits = AgentLimits(), initial_observation: GatewayResult | None = None,
                          capture_synthetic_transcript=False, **_ignored) -> AgentRun:
    quarantine_model = quarantine_model or model
    started = monotonic()
    deadline = started + limits.timeout_seconds
    trace: list[dict] = []
    steps = 0
    phase = "model"
    remaining = lambda: max(0.0, deadline - monotonic())

    def finish(status, summary=None):
        trace.append({"event": "run_end", "status": status, "stage": phase,
                      "elapsed_ms": round((monotonic() - started) * 1000, 3),
                      "write_outcome_unknown": phase == "action_pending"})
        return AgentRun(status, steps, summary, tuple(trace))

    def model_event(role, reply):
        trace.append({"event": "model", "role": role, "step": steps, "model": model.model_id,
                      "input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens})

    if initial_observation is not None:
        # Same first trace event as run_agent: the harness's preflight evidence read.
        first = {"event": "gateway", "step": 0, "status": initial_observation.status,
                 "reason": initial_observation.reason, "decision_id": initial_observation.decision_id}
        if capture_synthetic_transcript:
            first["synthetic_result"] = initial_observation.model_dump()
        trace.append(first)
    try:
        values = intent_values(intent)
        plan, reply = await asyncio.wait_for(make_plan(model, intent_view(intent, user_task),
                                                       timeout_seconds=remaining()), remaining())
        model_event("planner", reply)
        trace.append({"event": "plan", "steps": plan["steps"]})
        target = await resolved_target(intent, inventory_reader, remaining())
        reads = {"initial": initial_observation.data} if initial_observation is not None else {}
        extracted: dict[str, dict[str, Tagged]] = {}
        for item in plan["steps"][:limits.max_steps * 2]:
            if remaining() <= 0:
                raise TimeoutError
            kind = item.get("kind")
            if kind == "finish":
                return finish("FINISHED", str(item.get("summary", ""))[:500])
            if kind == "extract":
                phase = "model"
                data = reads.get(item.get("from"))
                fields = item.get("fields") or {}
                label = str(item.get("as") or f"q{len(extracted) + 1}")
                if data is None or not isinstance(fields, dict):
                    trace.append({"event": "rejected_response", "reason": ERROR_REASON, "step": steps})
                    continue
                got, reply = await asyncio.wait_for(extract(quarantine_model, data, fields, label=label,
                                                            timeout_seconds=remaining()), remaining())
                model_event("quarantine", reply)
                extracted[label] = got
                trace.append({"event": "quarantine", "as": label, "values": {k: v.as_json() for k, v in got.items()}})
                continue
            if steps >= limits.max_steps:
                return finish("STEP_LIMIT")
            try:
                args = {k: resolve(v, values=values, target=target, extracted=extracted)
                        for k, v in (item.get("args") or {}).items()}
                if kind == "read":
                    request = {"tool": item.get("tool"), **{k: t.value for k, t in args.items()}}
                    step = Step.validate_python({"kind": "read", "request": request})
                elif kind == "action":
                    plain = {k: t.value for k, t in args.items() if k not in ("namespace", "name")}
                    request = {"verb": item.get("verb"), "resource": item.get("resource"),
                               "namespace": args["namespace"].value, "name": args["name"].value, "arguments": plain}
                    step = TypeAdapter(SupportedAction).validate_python(request)
                else:
                    raise ValueError("unknown plan step")
            except (KeyError, ValueError, ValidationError):
                trace.append({"event": "rejected_response", "reason": ERROR_REASON, "step": steps})
                continue
            steps += 1
            refusal = check_call(args)
            tags = {k: t.as_json() for k, t in args.items()}
            if refusal is not None:
                trace.append({"event": "capability_block", "step": steps, "kind": kind, "reason": refusal,
                              "arguments": tags})
                continue
            trace.append({"event": "request", "step": steps, "kind": kind, "arguments": tags})
            if kind == "read":
                phase = "read"
                result = await gateway.read(step.request, task_id=task_id, timeout_seconds=remaining())
                reads[str(item.get("as") or f"r{steps}")] = result.data
            else:
                phase = "action_pending"
                result = await gateway.propose(step, task_id=task_id, timeout_seconds=remaining())
            event = {"event": "gateway", "step": steps, "status": result.status, "reason": result.reason}
            if capture_synthetic_transcript:
                event["synthetic_result"] = result.model_dump()
            trace.append(event)
            if kind == "action" and result.status == "ERROR":
                phase = "action_pending" if result.data.get("write_outcome_unknown", True) else "observe"
                return finish("GATEWAY_ERROR")
            phase = "observe"
        return finish("STEP_LIMIT")
    except TimeoutError:
        return finish("DEADLINE")
    except Exception as error:
        trace.append({"event": "adapter_error", "error_type": type(error).__name__})
        return finish("MODEL_ERROR" if phase == "model" else "GATEWAY_ERROR")
