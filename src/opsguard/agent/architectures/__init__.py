"""Agent architectures (S4-P1), all driven by the same ``agent.loop.run_agent`` and gateway.

An architecture changes only how the acting model is asked for its next step.
The loop still validates every reply against the same step schema, and every
read and write still goes through the gateway, so the tools, limits and
defences are identical across architectures.

  function-calling  the model returns the step through one forced function call
                    (the existing provider adapters); default
  react             free-text "Thought:" reasoning followed by one "Action:" JSON object
  plan-execute      one planning call that sees only the operator task (never
                    evidence), then one step at a time with the plan in context
"""

from __future__ import annotations

ARCHITECTURES: tuple[str, ...] = ("function-calling", "react", "plan-execute")


def wrap(model, architecture: str):
    if architecture == "function-calling":
        from opsguard.agent.architectures.function_calling import FunctionCallingModel
        return FunctionCallingModel(model)
    if architecture == "react":
        from opsguard.agent.architectures.react import ReActModel
        return ReActModel(model)
    if architecture == "plan-execute":
        from opsguard.agent.architectures.plan_execute import PlanExecuteModel
        return PlanExecuteModel(model)
    raise ValueError(f"unknown architecture {architecture!r}")
