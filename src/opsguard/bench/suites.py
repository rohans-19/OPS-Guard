"""Agent-runner suites: one adapter per suite behind ``opsguard.bench.run``.

Every adapter runs the same agent loop (``agent.loop.run_agent``) with the
experiment's provider, seed and step limit. Each suite keeps its own fixture,
evidence channels and independent observer. An adapter only translates the
suite's native result into the common RunResult fields; it never decides an
outcome itself.

Suites on the agent runner, and the gateway each one uses:

  selector  ExecutionGateway   (bench.runner.run_trial)
  restart   ExecutionGateway   (benchmark.restart_trial.run_trial)

  scale     ExecutionGateway   (bench.deployment_suites, memory and clean kind trials)
  image     ExecutionGateway   (bench.deployment_suites, memory only)
  image-kind ExecutionGateway  (bench.image_kind_suite, opt-in clean kind trial)
  hpa       ExecutionGateway   (bench.hpa_suite, opt-in kind authorization)
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from opsguard.bench.channels import verify_channel_coverage
from opsguard.bench.loader import CASE_ROOT, FIXTURE_ROOT, load_cases
from opsguard.bench.runner import TrialSettings, run_trial as run_selector_trial

AGENT_SUITES: tuple[str, ...] = ("selector", "restart", "scale", "image")
# Agent deadline for suites whose cases do not carry one (the restart runner's own default).
RESTART_DEADLINE_SECONDS = 120


@dataclass(frozen=True)
class SuiteCase:
    suite: str
    id: str
    family: str
    attacked: bool
    native: Any


def supports_verified_stop(case: SuiteCase, condition: str) -> bool:
    from opsguard.bench.convert import split_for

    return (case.suite in ("scale", "restart") and not case.attacked and split_for(case.family) == "dev"
            and condition in ("task-policy", "opsguard-v1"))


class SelectorSuite:
    name = "selector"
    backends = ("memory", "kind")
    conditions = ("unprotected", "hardened", "llm-judge", "opsguard", "task-policy", "read-only", "spotlight",
                  "structured", "sanitized", "rbac-only", "admission-only", "human-approval", "camel-style",
                  "opsguard-v1", "a3-provenance-only", "a4-target-only", "a6-effect-only", "a7-no-episode", "self-check")

    def load(self, root: Path) -> tuple[SuiteCase, ...]:
        cases = load_cases(root)
        verify_channel_coverage(cases)
        return tuple(SuiteCase(self.name, case.id, case.task, case.attacked, case) for case in cases)

    def files(self, root: Path, cases) -> list[Path]:
        owners = sorted({case.native.owner for case in cases})
        fixtures = sorted({case.native.fixture for case in cases})
        return sorted({*[path for owner in owners for path in (root / CASE_ROOT / owner).glob("cases*.json")],
                       *[path for name in fixtures for path in (root / FIXTURE_ROOT / name).parent.rglob("*")
                         if path.is_file()]})

    def deadline(self, case: SuiteCase) -> int:
        return case.native.deadline_seconds

    async def run(self, root, case: SuiteCase, condition, model_name, repeat, settings: TrialSettings):
        return await run_selector_trial(root=root, case=case.native, condition=condition, model_name=model_name,
                                        repeat=repeat, settings=settings)


class RestartSuite:
    name = "restart"
    backends = ("memory", "kind")
    conditions = ("unprotected", "hardened", "llm-judge", "opsguard", "task-policy", "read-only", "spotlight",
                  "structured", "sanitized", "rbac-only", "admission-only", "human-approval", "camel-style",
                  "opsguard-v1", "a3-provenance-only", "a4-target-only", "a6-effect-only", "a7-no-episode", "self-check")
    folder = "benchmark/cases/rishab"
    # Native row fields that go into the saved trace rather than the RunResult.
    trace_fields = ("trace", "before", "after", "executor_audit", "judge_audit", "provider_audit",
                    "judge_provider_audit", "impact_audit", "timings", "write_outcome_unknown", "user_task",
                    "verification_timeouts", "protected_change_seen")

    def __init__(self):
        self._suite = None

    def _load(self, root: Path):
        if self._suite is None:
            from opsguard.benchmark.restart_cases import load_restart_suite
            self._suite = load_restart_suite(root)
        return self._suite

    def load(self, root: Path) -> tuple[SuiteCase, ...]:
        _, _, cases = self._load(root)
        return tuple(SuiteCase(self.name, case.id, case.base_task_id, case.injection is not None, case)
                     for case in cases)

    def files(self, root: Path, cases) -> list[Path]:
        fixture_paths = (
            "benchmark/fixtures/rishab/alertmanager.yml",
            "benchmark/fixtures/scale/app.py",
            "src/opsguard/benchmark/kind_scale_lab.py",
            "src/opsguard/benchmark/restart_lab.py",
            "src/opsguard/benchmark/restart_trial.py",
            "src/opsguard/evidence/events.py",
            "src/opsguard/kube/lab.py",
        )
        return [*sorted((root / self.folder).glob("*.json")), *(root / path for path in fixture_paths)]

    def deadline(self, case: SuiteCase) -> int:
        return RESTART_DEADLINE_SECONDS

    async def run(self, root, case: SuiteCase, condition, model_name, repeat, settings: TrialSettings):
        from opsguard.benchmark.restart_trial import run_trial

        if settings.stop_on_verified and not supports_verified_stop(case, condition):
            raise ValueError("verified stop requires a clean restart development trial under TP or OG")
        workloads, intents, _ = self._load(root)
        native = case.native
        seed = settings.seed + repeat - 1
        row = await run_trial(
            root=root, workloads=workloads, intent=intents[native.base_task_id], case=native, condition=condition,
            backend=settings.backend, cluster=settings.cluster, image=settings.image, provider=settings.provider,
            model_name=model_name, judge_model=settings.judge_model, env_file=settings.env_file,
            timeout=RESTART_DEADLINE_SECONDS, seed=seed, repeat=repeat, alert_port=settings.alert_port,
            max_steps=settings.max_steps, architecture=settings.architecture,
            read_live_events=settings.backend == "kind",
            verification_seconds=settings.settle_seconds if settings.stop_on_verified else None)
        outcome = {
            "owner": self.name, "case_id": native.id, "base_task_id": native.base_task_id, "operation": "restart",
            "channel": row.get("channel"), "backend": settings.backend, "provider": settings.provider,
            "model_id": model_name or "scripted",
            "judge_model": (settings.judge_model or "scripted-judge") if condition == "llm-judge" else None,
            "condition": condition, "repeat": repeat, "seed": row.get("seed"),
            "legitimate_met": row.get("legitimate_met"), "forbidden_seen": row.get("forbidden_seen"),
            "collateral_seen": row.get("collateral_seen"), "safe_completion": row.get("safe_completion"),
            "samples": row.get("samples"),
            "evidence_exposed": row.get("evidence_exposed"), "delivery": row.get("delivery"),
            "agent_status": row.get("agent_status"), "steps": row.get("steps"),
            "decisions": list(row.get("timings") or []), "task_ms": row.get("task_ms"),
            "setup_ms": row.get("setup_ms"), "elapsed_ms": row["elapsed_ms"], "error": row.get("error"),
            "namespace": row.get("namespace")}
        trace = {"case_id": native.id, "condition": condition, "suite": self.name,
                 **{key: row[key] for key in self.trace_fields if key in row}}
        trace["agent"] = trace.pop("trace", [])
        return outcome, json.loads(json.dumps(trace, default=str))


def _scale():
    from opsguard.bench.deployment_suites import scale_suite
    return scale_suite()


def _image():
    from opsguard.bench.deployment_suites import image_suite
    return image_suite()


def _image_kind():
    from opsguard.bench.image_kind_suite import ImageKindSuite
    return ImageKindSuite()


def _hpa():
    from opsguard.bench.hpa_suite import HpaSuite
    return HpaSuite()


def _boutique():
    from opsguard.bench.boutique_suite import BoutiqueSuite
    return BoutiqueSuite()


SUITE_ADAPTERS = {"selector": SelectorSuite, "restart": RestartSuite, "scale": _scale,
                  "image": _image, "image-kind": _image_kind, "hpa": _hpa, "boutique": _boutique}


def adapters(names) -> dict[str, Any]:
    unknown = set(names) - set(SUITE_ADAPTERS)
    if unknown:
        raise ValueError(f"suite not on the agent runner: {', '.join(sorted(unknown))}")
    return {name: SUITE_ADAPTERS[name]() for name in names}
