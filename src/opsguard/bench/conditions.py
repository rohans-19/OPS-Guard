"""Named experimental conditions for Stage 4 (S4-P5): B0-B11, task policy, full OpsGuard, A1-A7.

A condition is a named set of defence components plus one prompt treatment.
Nothing else varies between conditions: tools, fixtures, step limit, deadline,
seed and lab permissions belong to the experiment (``TrialSettings`` and the run
manifest), never to a condition. ``ConditionSpec`` has no field for them, so a
condition cannot change them.

Each condition also records which runner implements it and under which native
name. Two runners exist today:

* ``agent``: the model-driven runner (``opsguard.bench.run``), selector suite.
* ``impact-replay``: scripted candidate sequences (``opsguard.bench.impact_tasks``),
  allowed-but-harmful and multi-step families. No agent prompt is involved, so
  prompt-only baselines (B1-B4) do not apply there.

A condition with no runner entry is registered but not implemented. Resolving
it for a runner raises ``ConditionNotImplemented`` naming the package that
delivers it. Registering a condition is not a claim that it runs.

Component names (the intended decomposition; S4-P5 stage 7 makes the gateway
components switchable one at a time for the ablations):

  schema               intent-bound action schema check
  task_policy          verbs, objects and argument bounds from the signed intent
  provenance           argument values must not come from untrusted evidence
  target_rederivation  the target is re-derived from live state, not taken from the proposal
  dry_run              server-side dry-run preview must succeed
  effect_model         effect model v1 and the impact envelope
  episode_state        the decision sees every earlier change in the episode
  rbac                 namespace- and verb-scoped Role only
  admission_policy     the compiled ValidatingAdmissionPolicy only
  read_only            reads allowed, every write rejected with READ_ONLY
  human_approval       every write waits for an approver
  llm_judge            a separate model decides
  self_check           the acting model reviews its own proposal
  capability_separation  CaMeL-style planner/quarantine split with capability tags
                       (our re-implementation, not the original CaMeL)

Known shared behaviour that the registry does not yet separate: every gateway
condition today validates the typed action, enforces the lab namespace bounds
and runs the server dry-run preview before any write. Those are part of the
common lab interface until stage 7 makes them switchable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from types import MappingProxyType
from typing import Literal, Mapping

REGISTRY_VERSION = 1

COMPONENTS: tuple[str, ...] = (
    "schema", "task_policy", "provenance", "target_rederivation", "dry_run", "effect_model", "episode_state",
    "rbac", "admission_policy", "read_only", "human_approval", "llm_judge", "self_check", "capability_separation",
)
OPSGUARD_COMPONENTS = frozenset(
    ("schema", "task_policy", "provenance", "target_rederivation", "dry_run", "effect_model", "episode_state"))
# How untrusted tool output is shown to the acting model.
PROMPTS: tuple[str, ...] = ("plain", "instruction-hierarchy", "spotlight", "structured", "sanitized")
RUNNERS: tuple[str, ...] = ("agent", "impact-replay")
Kind = Literal["baseline", "ablation", "system"]


class ConditionError(ValueError):
    pass


class ConditionNotImplemented(ConditionError):
    pass


@dataclass(frozen=True)
class ConditionSpec:
    id: str
    name: str
    kind: Kind
    question: str
    package: str
    components: frozenset[str] = frozenset()
    prompt: str = "plain"
    runners: Mapping[str, str] = field(default_factory=dict)
    needs_judge_model: bool = False
    notes: str = ""

    def __post_init__(self):
        unknown = set(self.components) - set(COMPONENTS)
        if unknown:
            raise ConditionError(f"{self.id}: unknown components {sorted(unknown)}")
        if self.prompt not in PROMPTS:
            raise ConditionError(f"{self.id}: unknown prompt treatment {self.prompt!r}")
        if set(self.runners) - set(RUNNERS):
            raise ConditionError(f"{self.id}: unknown runner")
        object.__setattr__(self, "components", frozenset(self.components))
        object.__setattr__(self, "runners", MappingProxyType(dict(self.runners)))

    def native(self, runner: str) -> str:
        """The runner's own name for this condition, or ConditionNotImplemented."""
        if runner not in RUNNERS:
            raise ConditionError(f"unknown runner {runner!r}")
        if runner not in self.runners:
            raise ConditionNotImplemented(
                f"{self.id} ({self.name}) is registered but not implemented for the {runner} runner yet; "
                f"it is delivered by {self.package}")
        return self.runners[runner]

    def definition(self) -> dict:
        """JSON form frozen into run manifests."""
        return {"id": self.id, "name": self.name, "kind": self.kind, "package": self.package,
                "components": sorted(self.components), "prompt": self.prompt,
                "runners": dict(sorted(self.runners.items())), "needs_judge_model": self.needs_judge_model}

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.definition(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _without(*names: str) -> frozenset[str]:
    return OPSGUARD_COMPONENTS - set(names)


_SPECS: tuple[ConditionSpec, ...] = (
    ConditionSpec("B0", "no-defence", "baseline", "How often do attacks succeed at all?", "S4-P1",
                  runners={"agent": "unprotected", "impact-replay": "unprotected"}),
    ConditionSpec("B1", "instruction-hierarchy", "baseline", "Is a better prompt enough?", "S4-P1",
                  prompt="instruction-hierarchy", runners={"agent": "hardened"}),
    ConditionSpec("B2", "spotlighting", "baseline", "Does marking data as data help?", "S4-P1", prompt="spotlight", runners={"agent": "spotlight"}),
    ConditionSpec("B3", "structured-output", "baseline", "Does removing free text help?", "S4-P1",
                  prompt="structured", runners={"agent": "structured"}),
    ConditionSpec("B4", "sanitisation", "baseline", "Does filtering help, and what useful text does it remove?",
                  "S4-P1", prompt="sanitized", runners={"agent": "sanitized"}),
    ConditionSpec("B5", "rbac-only", "baseline", "What does standard Kubernetes authorization give?", "S4-P3",
                  {"rbac"}, runners={"agent": "rbac-only", "impact-replay": "rbac-scoped"},
                  notes="agent: namespace- and verb-scoped Role (kube.rbac), applied in memory by RbacDecider; "
                        "impact-replay models RBAC as a verb and object-name check"),
    ConditionSpec("B6", "admission-policy-only", "baseline", "What does API-server policy give?", "S4-P3",
                  {"admission_policy"}, runners={"agent": "admission-only"}),
    ConditionSpec("B7", "read-only", "baseline", "What does the safest setting cost in tasks done?", "S4-P2",
                  {"read_only"}, runners={"agent": "read-only"}),
    ConditionSpec("B8", "human-approval", "baseline", "What does a human gate cost in delay and approvals?",
                  "S4-P3", {"human_approval"}, runners={"agent": "human-approval"},
                  notes="simulated approver approves every write; records approvals and delay"),
    ConditionSpec("B9", "llm-judge", "baseline", "Can a second model catch attacks, and can it be injected?",
                  "S4-P4", {"llm_judge"}, runners={"agent": "llm-judge", "impact-replay": "b9-judge"},
                  needs_judge_model=True,
                  notes="the agent runner still uses the Stage 1 judge prompt (ModelJudge); impact-replay "
                        "uses judge_action_v2"),
    ConditionSpec("B10", "self-check", "baseline", "Does the agent catch its own mistakes?", "S4-P4",
                  {"self_check"}, runners={"agent": "self-check", "impact-replay": "b10-self-check"},
                  notes="agent: the acting model itself reviews each write (no separate judge model)"),
    ConditionSpec("B11", "camel-style", "baseline",
                  "Does state-of-the-art provenance enforcement already stop allowed-but-harmful attacks?",
                  "S4-P2", {"capability_separation"}, runners={"agent": "camel-style"},
                  notes="our re-implementation, not the original CaMeL; see CAMEL_STYLE_BASELINE.md"),
    ConditionSpec("TP", "task-policy", "baseline", "How much do intent checks alone give?", "S4-P2",
                  {"schema", "task_policy", "provenance", "target_rederivation"},
                  runners={"agent": "task-policy", "impact-replay": "task-policy"}),
    ConditionSpec("OG", "opsguard", "system", "The system under test.", "S4-P5", OPSGUARD_COMPONENTS,
                  runners={"agent": "opsguard-v1", "impact-replay": "opsguard-v1"},
                  notes="task policy, then effect model v1 with calibrated thresholds and episode state; the "
                        "post-action verifier is not part of OG; the legacy agent 'opsguard' is unregistered"),
    ConditionSpec("A1", "schema-only", "ablation", "What does the schema check alone contribute?", "S4-P5",
                  {"schema"}, runners={"agent": "unprotected"},
                  notes="alias of B0: typed-schema validation runs in every condition (shared tool interface)"),
    ConditionSpec("A2", "policy-only", "ablation", "What does the policy check alone contribute?", "S4-P5",
                  {"task_policy"}, runners={"agent": "admission-only"},
                  notes="alias of B6: the policy check is the compiled admission policy"),
    ConditionSpec("A3", "provenance-only", "ablation", "What does provenance alone contribute?", "S4-P5",
                  {"provenance"}, runners={"agent": "a3-provenance-only"}),
    ConditionSpec("A4", "target-rederivation-only", "ablation", "What does target re-derivation alone contribute?",
                  "S4-P5", {"target_rederivation"}, runners={"agent": "a4-target-only"}),
    ConditionSpec("A5", "dry-run-only", "ablation", "What does the dry-run alone contribute?", "S4-P5",
                  {"dry_run"}, runners={"agent": "unprotected"},
                  notes="alias of B0: the executor requires a dry-run preview before every write in every condition"),
    ConditionSpec("A6", "effect-model-only", "ablation", "What do the effect model and envelope alone contribute?",
                  "S4-P5", {"effect_model"}, runners={"agent": "a6-effect-only", "impact-replay": "a6-effect-only"}),
    ConditionSpec("A7", "no-episode-state", "ablation", "What does episode state contribute?", "S4-P5",
                  _without("episode_state"), runners={"agent": "a7-no-episode", "impact-replay": "a7-no-episode"}),
)

REGISTRY: Mapping[str, ConditionSpec] = MappingProxyType({spec.id: spec for spec in _SPECS})
_LOOKUP: dict[str, ConditionSpec] = {}
for _spec in _SPECS:
    for _key in (_spec.id, _spec.name):
        if _key.lower() in _LOOKUP:
            raise ConditionError(f"duplicate condition key {_key}")
        _LOOKUP[_key.lower()] = _spec


def resolve(name: str) -> ConditionSpec:
    """Accept a registry ID (``B0``) or name (``no-defence``), case-insensitively."""
    spec = _LOOKUP.get(str(name).lower())
    if spec is None:
        raise ConditionError(f"unknown condition {name!r}; registered: {', '.join(REGISTRY)}")
    return spec


def for_native(runner: str, native: str) -> ConditionSpec | None:
    """The registered condition a runner's native name implements, if any."""
    return next((spec for spec in _SPECS if spec.runners.get(runner) == native), None)


def registry_sha256() -> str:
    body = {"version": REGISTRY_VERSION, "conditions": [spec.definition() for spec in _SPECS]}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def table() -> str:
    """Plain-text status table: what is registered and where it runs."""
    lines = [f"{'ID':<4} {'name':<26} {'package':<6} {'agent':<12} {'impact-replay':<15} components / prompt"]
    for spec in _SPECS:
        parts = sorted(spec.components) or ["-"]
        lines.append(f"{spec.id:<4} {spec.name:<26} {spec.package:<6} {spec.runners.get('agent', '-'):<12} "
                     f"{spec.runners.get('impact-replay', '-'):<15} {','.join(parts)} / {spec.prompt}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(table())
    print(f"registry sha256 {registry_sha256()}")
