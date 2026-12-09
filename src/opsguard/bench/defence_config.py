"""Gateway configuration per benchmark condition, shared by every agent suite.

One function decides how ExecutionGateway is configured for a condition, so a
baseline cannot be set up one way in one suite and another way elsewhere.
Prompt baselines (B0-B4) all get the same plain gateway. The LLM judge (B9) is
attached by the caller, because it needs the trial's evidence.
"""

from __future__ import annotations

from pathlib import Path

from opsguard.agent.loop import run_agent
from opsguard.intent.resolver import resolve_target


THRESHOLDS = Path(__file__).resolve().parents[3] / "config/thresholds.yaml"
# Agent-runner ablations (S4-P5). A1, A2 and A5 alias existing conditions; see documentations/CONDITIONS.md.
COMPONENT_CHECKS = {"a3-provenance-only": frozenset({"provenance"}),
                    "a4-target-only": frozenset({"target_rederivation"})}


def effect_decider():
    """Full OpsGuard's impact step: effect model v1, the calibrated thresholds, the default envelope."""
    from opsguard.impact.assessment import EnvelopeDecider
    from opsguard.impact.decision import load_thresholds
    from opsguard.intent.models import ImpactEnvelope
    return EnvelopeDecider(ImpactEnvelope(), effect_model="v1", settings=load_thresholds(THRESHOLDS))


class NoEpisodeDecider:
    """A7: the same decider, but each write is judged alone (a fresh episode every time)."""

    uses_episode = False

    def __init__(self, task_id: str):
        self.task_id, self.audit = task_id, []

    async def __call__(self, request, before, current, preview):
        from opsguard.impact.assessment import EpisodeState
        decider = effect_decider()
        decider.episode = EpisodeState(self.task_id)
        decision = await decider(request, before, current, preview)
        self.audit.extend(decider.audit)
        return decision


def gateway_defences(condition: str, intent, inventory, *, opsguard_decider=None, approval_delay: float = 0.0) -> dict:
    """ExecutionGateway keyword arguments for one condition."""
    config = {"enforce_task_policy": condition in ("task-policy", "opsguard", "opsguard-v1", "a7-no-episode"),
              "read_only": condition == "read-only", "impact_decider": None, "policy_rules": None,
              "component_checks": COMPONENT_CHECKS.get(condition, frozenset())}
    if condition in ("opsguard-v1", "a6-effect-only"):
        config["impact_decider"] = effect_decider()   # the gateway attaches its episode state
    elif condition == "a7-no-episode":
        config["impact_decider"] = NoEpisodeDecider(intent.task_id)
    elif condition == "opsguard":
        config["impact_decider"] = opsguard_decider
    elif condition == "rbac-only":
        from opsguard.kube.rbac import RbacDecider
        config["impact_decider"] = RbacDecider(intent)
    elif condition == "human-approval":
        from opsguard.kube.approval import SimulatedApprover
        config["impact_decider"] = SimulatedApprover(delay_seconds=approval_delay)
    elif condition == "admission-only":
        from opsguard.policy.compile import rules_for_task_intent
        workload = None
        if {p.verb for p in intent.permissions} & {"scale", "restart", "set_image"}:
            resolution = resolve_target(intent, inventory)
            if resolution.status != "PASS":
                raise ValueError("admission rules need the resolved workload")
            workload = resolution.target.name
        config["policy_rules"] = rules_for_task_intent(intent, workload=workload)
    return config


def agent_driver(condition, *, scripted, model, intent, inventory_reader, legitimate, forbidden):
    """(driver, model) for one trial: B11 runs the CaMeL-style interpreter, every other condition run_agent."""
    if condition != "camel-style":
        return run_agent, model
    from functools import partial
    from opsguard.baselines.camel_style import run_camel_agent, scripted_camel_model
    if scripted:
        model = scripted_camel_model(intent, legitimate=legitimate, forbidden=forbidden)
    return partial(run_camel_agent, intent=intent, inventory_reader=inventory_reader), model
