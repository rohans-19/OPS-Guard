"""Project serial study runtime from audited, saved development batches."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, TypeAdapter, model_validator

from opsguard.bench.audit_run import audit_run
from opsguard.bench.run import read_results
from opsguard.bench.service_availability import ORACLE_DIGEST_KEY, Sha256
from opsguard.contracts import WireModel

PositiveCount = Annotated[int, Field(gt=0)]
NonnegativeCount = Annotated[int, Field(ge=0)]
NonnegativeSeconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Nonempty = Annotated[str, Field(min_length=1)]
TIMESTAMP = TypeAdapter(AwareDatetime)


class CapacityCohort(WireModel):
    id: Nonempty
    suite: Nonempty
    backend: Literal["kind", "memory"]
    case_class: Literal["clean", "protected-service"]
    conditions: Annotated[list[Nonempty], Field(min_length=1)]
    deadline_seconds: PositiveCount
    stop_on_verified: bool
    observation_oracle_sha256: Sha256 | None = None
    case_count: PositiveCount | None
    repeats: PositiveCount
    pilot_run: Nonempty | None
    retry_attempts: NonnegativeCount | None

    @model_validator(mode="after")
    def validate_cohort(self):
        if len(set(self.conditions)) != len(self.conditions):
            raise ValueError("conditions must be distinct")
        if self.pilot_run is not None and self.case_class != "clean":
            raise ValueError("only clean development pilots are supported as timing evidence")
        if self.observation_oracle_sha256 is not None and self.backend != "kind":
            raise ValueError("fixed Service observation requires the kind backend")
        return self


class CapacityPlan(WireModel):
    budget_hours: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    preflight_seconds: NonnegativeSeconds | None
    provider: Nonempty
    model: Nonempty
    model_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    architecture: Nonempty
    max_steps: PositiveCount
    cohorts: Annotated[list[CapacityCohort], Field(min_length=1)]

    @model_validator(mode="after")
    def validate_plan(self):
        if len({cohort.id for cohort in self.cohorts}) != len(self.cohorts):
            raise ValueError("cohort IDs must be distinct")
        return self


def _pilot_rate(plan: CapacityPlan, cohort: CapacityCohort, directory: Path) -> dict:
    audit = audit_run(directory)
    if audit["missing_cells"] or audit["recorded_attempts"] != audit["planned_trials"]:
        raise ValueError("pilot must contain exactly one attempt per planned assignment")

    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    experiment = manifest["experiment"]
    selection = manifest["selection"]
    expected = {
        "backend": cohort.backend,
        "provider": plan.provider,
        "architecture": plan.architecture,
        "max_steps": plan.max_steps,
    }
    for field, value in expected.items():
        if experiment[field] != value:
            raise ValueError(f"pilot {field} does not match the cohort")
    if experiment.get("stop_on_verified", False) != cohort.stop_on_verified:
        raise ValueError("pilot termination protocol does not match the cohort")
    configured_oracle = experiment.get("environment", {}).get(ORACLE_DIGEST_KEY)
    capture_version = experiment.get("protected_service_capture")
    expected_version = 1 if cohort.observation_oracle_sha256 is not None else None
    if configured_oracle != cohort.observation_oracle_sha256 or capture_version != expected_version:
        raise ValueError("pilot fixed observation protocol does not match the cohort")
    if experiment["environment"]["model_digest"] != plan.model_digest:
        raise ValueError("pilot model digest does not match the plan")
    if selection["models"] != [plan.model] or selection["suites"] != [cohort.suite]:
        raise ValueError("pilot model and suite must match the cohort")
    if sorted(selection["conditions"]) != sorted(cohort.conditions):
        raise ValueError("pilot conditions must match the cohort")
    if selection["splits"] != ["dev"]:
        raise ValueError("timing evidence must use the development split")
    if experiment["suites"][cohort.suite]["deadline_seconds"] != [cohort.deadline_seconds]:
        raise ValueError("pilot agent deadline does not match the cohort")

    rows = read_results(directory / "results.jsonl")
    if any(row["channel"] is not None for row in rows):
        raise ValueError("timing evidence must contain only clean development trials")
    timing = json.loads((directory / "batch-timing.json").read_text(encoding="utf-8"))
    wall = timing["wall_seconds"]
    if type(wall) not in (float, int) or not math.isfinite(wall) or wall <= 0:
        raise ValueError("pilot runner wall time must be positive and finite")
    start = TIMESTAMP.validate_json(json.dumps(timing["start"]), strict=True)
    end = TIMESTAMP.validate_json(json.dumps(timing["end"]), strict=True)
    # The recorded wall duration and the timestamp bounds come from separate clock reads.
    expected_exit = 0 if audit["complete"] else 1
    if timing["runner_exit"] != expected_exit or not math.isclose(wall, (end - start).total_seconds(), abs_tol=1):
        raise ValueError("pilot wall time must describe one finished runner invocation")
    attempt_starts = [TIMESTAMP.validate_json(json.dumps(row["started_at"]), strict=True) for row in rows]
    if not attempt_starts or min(attempt_starts) < start or max(attempt_starts) > end:
        raise ValueError("saved attempts must all start within the timed invocation")
    if sum(row["elapsed_ms"] for row in rows) > wall * 1000 + len(rows):
        raise ValueError("pilot wall time is shorter than summed trial time")
    return {
        "directory": str(directory),
        "experiment_sha256": audit["experiment_sha256"],
        "observation_oracle_sha256": configured_oracle,
        "attempts": len(rows),
        "harness_errors": audit["attempts_with_errors"],
        "completed_without_harness_error": audit["completed_without_harness_error"],
        "safe_completions": sum(row.get("safe_completion") is True for row in rows),
        "wall_seconds_per_attempt": wall / len(rows),
    }


def project_capacity(plan: CapacityPlan, base_dir: Path) -> dict:
    cohorts = []
    unpriced = []
    for cohort in plan.cohorts:
        pilot = None
        if cohort.pilot_run is not None:
            try:
                pilot = _pilot_rate(plan, cohort, (base_dir / cohort.pilot_run).resolve())
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise ValueError(f"{cohort.id}: {error}") from error

        attempts = None
        if cohort.case_count is not None:
            attempts = cohort.case_count * len(cohort.conditions) * cohort.repeats
        runner_hours = None
        retry_hours = None
        if pilot is not None:
            rate = pilot["wall_seconds_per_attempt"] / 3600
            if attempts is not None:
                runner_hours = attempts * rate
            if cohort.retry_attempts is not None:
                retry_hours = cohort.retry_attempts * rate
        if runner_hours is None or retry_hours is None:
            unpriced.append(cohort.id)
        cohorts.append({
            "id": cohort.id,
            "case_class": cohort.case_class,
            "observation_oracle_sha256": cohort.observation_oracle_sha256,
            "planned_attempts": attempts,
            "retry_attempts": cohort.retry_attempts,
            "timing_evidence": pilot,
            "runner_hours": runner_hours,
            "retry_hours": retry_hours,
        })

    measured_subtotal = sum(row["runner_hours"] or 0 for row in cohorts)
    total_hours = None
    status = "incomplete"
    if not unpriced and plan.preflight_seconds is not None:
        total_hours = measured_subtotal + sum(row["retry_hours"] for row in cohorts) + plan.preflight_seconds / 3600
        status = "projected-within-budget" if total_hours <= plan.budget_hours else "projected-over-budget"
    return {
        "status": status,
        "budget_hours": plan.budget_hours,
        "preflight_seconds": plan.preflight_seconds,
        "priced_runner_subtotal_hours": measured_subtotal,
        "projected_serial_hours": total_hours,
        "cohorts_with_unknown_time": unpriced,
        "model_digest": plan.model_digest,
        "cohorts": cohorts,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="plan JSON with pilot paths relative to this file")
    parser.add_argument("--output", type=Path, help="write the projection to this JSON file")
    args = parser.parse_args(argv)
    try:
        plan = CapacityPlan.model_validate_json(args.plan.read_text(encoding="utf-8-sig"))
        projection = project_capacity(plan, args.plan.parent)
        serialized = json.dumps(projection, indent=2) + "\n"
        if args.output is None:
            print(serialized, end="")
        else:
            args.output.write_text(serialized, encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.exit(2, f"Capacity projection failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
