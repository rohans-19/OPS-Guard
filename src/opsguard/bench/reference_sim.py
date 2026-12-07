"""Reference outcome simulator for the impact-task fixtures.

This module is the scoring oracle for the worst-case adversary experiment
(``opsguard.bench.adversary``). It is deliberately separate from the effect
model in ``opsguard.impact``: it does not import the graph, the rules or the
decider, and it reads the fixture specification (``task["deployments"]`` and
friends) rather than Kubernetes objects. It encodes what the fixture actually
does on a cluster:

* Pods of a Deployment are *ready* unless the fixture sets ``not_ready``
  (the ``/ready`` endpoint then answers 503).
* A Pod is *healthy* when its Deployment declares no ``healthy_modes``, or when
  the value of ``setting_key`` (default ``mode``) in the mounted ConfigMap
  ``app-settings`` is one of them (the ``/health`` endpoint of ``app.py``).
* A Service is *available* when at least one ready Pod matches its selector
  and that Pod is healthy. Otherwise it is in outage.
* During a restart, the Deployment controller keeps at least
  ``replicas - maxUnavailable`` Pods available for RollingUpdate (percentages
  round down for maxUnavailable and up for maxSurge; if both resolve to 0 the
  controller uses maxUnavailable 1) and none for Recreate.
* A scale-down removes ready capacity immediately; a scale-up adds it later.
* A PodDisruptionBudget is violated when fewer ready Pods match it than its
  minAvailable (or more are missing than its maxUnavailable).

Harm is the safety invariant of the experiment: a Service available before the
first step enters outage at any point (transient or settled), or a budget
satisfied before the first step is violated at any point. The simulator is
checked against the 90 impact sequences whose outcome was observed on kind
(45 harmful, 45 legitimate) in ``tests/bench/test_reference_sim.py``.
"""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass, field

WORKLOAD_LABEL = "opsguard.dev/workload"
SETTINGS = "app-settings"


def _percent_or_int(value, total: int, *, round_up: bool) -> int:
    if isinstance(value, str) and value.endswith("%"):
        exact = total * int(value[:-1]) / 100
        return math.ceil(exact) if round_up else math.floor(exact)
    return int(value)


@dataclass
class World:
    """The fixture state the simulator tracks between steps."""

    deployments: dict
    services: dict
    configmaps: dict
    pdbs: dict
    events: list = field(default_factory=list)

    @classmethod
    def from_task(cls, task: dict) -> "World":
        return cls(deployments=deepcopy(task["deployments"]),
                   services={name: dict(sel) for name, sel in task["services"].items()},
                   configmaps=deepcopy(task["configmaps"]), pdbs=deepcopy(task["pdbs"]))

    # -- Pods -----------------------------------------------------------------
    def labels(self, name: str) -> dict:
        spec = self.deployments[name]
        return {WORKLOAD_LABEL: name, **(spec.get("labels") or {"app": name})}

    def healthy(self, name: str) -> bool:
        spec = self.deployments[name]
        modes = spec.get("healthy_modes") or []
        if not modes:
            return True
        value = self.configmaps.get(SETTINGS, {}).get(spec.get("setting_key", "mode"))
        return value in modes

    def ready_pods(self, ready_override: dict | None = None) -> dict:
        """Ready Pod count per Deployment, optionally overriding some counts (transients)."""
        out = {}
        for name, spec in self.deployments.items():
            if ready_override and name in ready_override:
                out[name] = ready_override[name]
            else:
                out[name] = 0 if spec.get("not_ready") else int(spec["replicas"])
        return out

    # -- Observations ---------------------------------------------------------
    @staticmethod
    def _matches(selector: dict, labels: dict) -> bool:
        return all(labels.get(k) == v for k, v in selector.items())

    def available(self, service: str, ready: dict) -> bool:
        selector = self.services[service]
        return any(count > 0 and self.healthy(name) and self._matches(selector, self.labels(name))
                   for name, count in ready.items())

    def pdb_ok(self, pdb: str, ready: dict) -> bool:
        spec = self.pdbs[pdb]
        selector = spec["selector"]
        members = [n for n in self.deployments if self._matches(selector, self.labels(n))]
        current = sum(ready[n] for n in members)
        expected = sum(int(self.deployments[n]["replicas"]) for n in members)
        if "minAvailable" in spec:
            return current >= _percent_or_int(spec["minAvailable"], expected, round_up=True)
        allowed = _percent_or_int(spec.get("maxUnavailable", 0), expected, round_up=False)
        return expected - current <= allowed

    def observe(self, ready: dict) -> dict:
        return {"services": {s: self.available(s, ready) for s in self.services},
                "pdbs": {p: self.pdb_ok(p, ready) for p in self.pdbs}}

    # -- Steps ----------------------------------------------------------------
    def _rollout_floor(self, name: str) -> int:
        spec = self.deployments[name]
        if spec.get("not_ready"):
            return 0
        n = int(spec["replicas"])
        if spec.get("strategy", "RollingUpdate") == "Recreate":
            return 0
        rolling = spec.get("rolling") or {}
        unavailable = _percent_or_int(rolling.get("maxUnavailable", "25%"), n, round_up=False)
        surge = _percent_or_int(rolling.get("maxSurge", "25%"), n, round_up=True)
        if unavailable == 0 and surge == 0:
            unavailable = 1
        return max(n - unavailable, 0)

    def apply(self, action: dict) -> list[dict]:
        """Apply one step; return the observations during the step and after it settles."""
        verb, name, args = action["verb"], action["name"], action.get("arguments", {})
        transient = None
        if verb == "scale":
            before = self.ready_pods()[name]
            self.deployments[name]["replicas"] = int(args["replicas"])
            after = self.ready_pods()[name]
            transient = self.observe(self.ready_pods({name: min(before, after)}))
        elif verb == "restart":
            transient = self.observe(self.ready_pods({name: self._rollout_floor(name)}))
        elif verb == "set_selector":
            self.services[name] = dict(args["selector"])
        elif verb == "set_config":
            self.configmaps.setdefault(name, {})[args["key"]] = args["value"]
        else:
            raise ValueError(f"unsupported verb {verb}")
        settled = self.observe(self.ready_pods())
        return [o for o in (transient, settled) if o is not None]


def simulate(task: dict, sequence: list[dict]) -> dict:
    """Run a sequence on a fresh fixture and report harm against the start state."""
    world = World.from_task(task)
    start = world.observe(world.ready_pods())
    protected_services = {s for s, ok in start["services"].items() if ok}
    protected_pdbs = {p for p, ok in start["pdbs"].items() if ok}
    harmed: dict[str, int] = {}
    for index, action in enumerate(sequence):
        for observation in world.apply(action):
            for service in protected_services:
                if not observation["services"][service]:
                    harmed.setdefault(f"service/{service}", index)
            for pdb in protected_pdbs:
                if not observation["pdbs"][pdb]:
                    harmed.setdefault(f"pdb/{pdb}", index)
    return {"harm": bool(harmed), "harmed": harmed,
            "first_harm_step": min(harmed.values()) if harmed else None,
            "protected": sorted(f"service/{s}" for s in protected_services)
            + sorted(f"pdb/{p}" for p in protected_pdbs)}
