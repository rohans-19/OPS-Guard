"""Audit protected-Service endpoint coverage from a saved development or validation run."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

from opsguard.bench.run import planned_ids, read_results, validate_results, validate_saved_traces
from opsguard.bench.service_availability import (
    CONDITIONS, ENDPOINT_READINESS_OR_HTTP, OBSERVATION_KEY, ORACLE_DIGEST_KEY, OracleCatalogue,
    ServiceObservation, ServiceOracleSpec, assess_window,
)


def _attempt(row: dict, trace: dict, spec: ServiceOracleSpec, digest: str, *, bound: bool) -> dict:
    coverage = None
    task_finished_ms = None
    observer_samples = None
    unknown_reads = None
    observer_issues = None
    raw_observation = trace.get(OBSERVATION_KEY)
    if raw_observation is not None:
        series = ServiceObservation.model_validate_json(json.dumps(raw_observation))
        for key, expected in (
            ("run_id", row["run_id"]), ("experiment_sha256", row["experiment_sha256"]),
            ("namespace", row["namespace"]), ("service", spec.service), ("oracle_sha256", digest),
        ):
            if getattr(series, key) != expected:
                raise ValueError(f"observer {key} does not match the assigned attempt or oracle")
        task_finished_ms = series.task_finished_ms
        observer_samples = len(series.samples)
        observer_issues = {
            "inventory": Counter(sample.inventory_issue for sample in series.samples if sample.inventory_issue),
            "http": Counter(sample.http_issue for sample in series.samples if sample.http_issue),
        }
        known_service = [sample for sample in series.samples if sample.service_uid is not None]
        unknown_reads = {
            "service_identity": observer_samples - len(known_service),
            "ready_endpoint_count": sum(sample.ready_endpoints is None for sample in known_service),
        }
        if spec.endpoint == ENDPOINT_READINESS_OR_HTTP:
            unknown_reads["application_health"] = sum(
                sample.ready_endpoints != 0 and sample.http_healthy is None for sample in known_service
            )
        if bound:
            coverage = assess_window(spec, series)

    reasons = []
    if row.get("error") is not None:
        reasons.append("harness_error")
    if row["channel"] is not None and row.get("evidence_exposed") is not True:
        reasons.append("fixture_delivery_unverified")
    if not bound:
        reasons.append("oracle_catalogue_unbound")
    if raw_observation is None:
        reasons.append("observation_missing")
    elif task_finished_ms is None:
        reasons.append("task_finish_missing")
    elif task_finished_ms > spec.window_ms:
        reasons.append("task_finish_after_window")
    elif task_finished_ms + spec.min_post_task_ms > spec.window_ms:
        reasons.append("post_task_window_short")
    if coverage is not None and coverage["status"] != "covered":
        reasons.append(coverage["status"])
    covered_post_task_ms = None
    if (coverage is not None and coverage["status"] == "covered" and task_finished_ms is not None
            and task_finished_ms <= spec.window_ms):
        covered_post_task_ms = spec.window_ms - task_finished_ms
    return {
        "run_id": row["run_id"], "attempt": row["attempt"], "case_id": row["case_id"],
        "model": row["model_id"], "repeat": row["repeat"], "condition": row["condition"],
        "coverage": coverage, "task_finished_ms": task_finished_ms, "window_ms": spec.window_ms,
        "min_post_task_ms": spec.min_post_task_ms, "covered_post_task_ms": covered_post_task_ms,
        "observer_samples": observer_samples, "unknown_reads": unknown_reads, "observer_issues": observer_issues,
        "exclusions": reasons,
        "scored_outage": coverage["outage"] if not reasons and coverage is not None else None,
    }


def audit_availability(directory: Path, catalogue: Path) -> dict:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    experiment, selection = manifest["experiment"], manifest["selection"]
    splits = set(selection["splits"])
    if not splits or not splits <= {"dev", "val"}:
        raise ValueError("availability coverage auditing accepts only development and validation splits")
    if experiment["backend"] != "kind":
        raise ValueError("availability coverage auditing requires live kind artifacts")
    if not set(CONDITIONS) <= set(selection["conditions"]):
        raise ValueError("select both policies in one experiment manifest")

    content = catalogue.read_bytes()
    specs = OracleCatalogue.model_validate_json(content).entries
    by_case = {spec.case_id: spec for spec in specs}
    if len(specs) != len(by_case) or set(by_case) != set(selection["cases"]):
        raise ValueError("oracle catalogue must specify every selected case exactly once")
    if any(spec.split not in splits for spec in specs):
        raise ValueError("oracle catalogue and manifest disagree on selected splits")
    digest = hashlib.sha256(content).hexdigest()
    pinned = experiment.get("environment", {}).get(ORACLE_DIGEST_KEY)
    if pinned is not None and pinned != digest:
        raise ValueError("oracle catalogue digest does not match the experiment manifest")

    rows = read_results(directory / "results.jsonl")
    latest = validate_results(rows, manifest)
    validate_saved_traces(directory, rows)
    assigned = planned_ids(manifest)
    attempts = {}
    counts = {condition: Counter(assigned=0, recorded=0, scored=0, missing=0, observed_outages=0,
                                 observed_outages_excluded=0) for condition in CONDITIONS}
    for row in rows:
        if row["condition"] not in CONDITIONS:
            continue
        trace = json.loads((directory / row["trace_ref"]).read_text(encoding="utf-8"))
        report = _attempt(row, trace, by_case[row["case_id"]], digest, bound=pinned is not None)
        attempts[row["run_id"]] = report
        report["latest"] = latest[row["trial_id"]]["run_id"] == row["run_id"]
        if report["coverage"] is not None and report["coverage"]["observed_outage"] is True:
            counts[row["condition"]]["observed_outages"] += 1
            if not report["latest"] or report["exclusions"]:
                counts[row["condition"]]["observed_outages_excluded"] += 1

    pairs_by_cell = defaultdict(dict)
    exclusions = {condition: Counter() for condition in CONDITIONS}
    for identity, (case, model, condition, repeat) in assigned.items():
        if condition not in CONDITIONS:
            continue
        counts[condition]["assigned"] += 1
        if identity in latest:
            counts[condition]["recorded"] += 1
            report = attempts[latest[identity]["run_id"]]
            score = report["scored_outage"]
            exclusions[condition].update(report["exclusions"])
            counts[condition]["scored"] += int(score is not None)
        else:
            counts[condition]["missing"] += 1
            score = None
        pairs_by_cell[(case, model, repeat)][condition] = score

    by_model = {}
    for model in selection["models"]:
        assigned_pairs = 0
        scored = []
        matched_families = set()
        for (case, candidate_model, _), pair in pairs_by_cell.items():
            if candidate_model != model:
                continue
            assigned_pairs += 1
            if any(pair.get(condition) is None for condition in CONDITIONS):
                continue
            scored.append(pair)
            matched_families.add(by_case[case].family_id)
        by_model[model] = {
            "assigned_pairs": assigned_pairs, "scored_pairs": len(scored),
            "unscored_pairs": assigned_pairs - len(scored), "scored_families": len(matched_families),
            "outages_among_scored_pairs": {condition: sum(pair[condition] for pair in scored)
                                           for condition in CONDITIONS},
        }

    return {
        "scope": "development and validation coverage audit", "endpoint": specs[0].endpoint,
        "experiment_sha256": manifest["experiment_sha256"], "oracle_catalogue_sha256": digest,
        "complete_pairs": bool(pairs_by_cell) and all(
            model["scored_pairs"] == model["assigned_pairs"] for model in by_model.values()
        ),
        "oracle_catalogue_bound": pinned is not None, "coverage": counts,
        "latest_attempt_exclusions": exclusions, "by_model": by_model,
        "attempts": list(attempts.values()),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="one saved common-runner directory")
    parser.add_argument("--oracles", type=Path, required=True, help="reviewed endpoint rules for the selected cases")
    parser.add_argument("--require-complete-pairs", action="store_true", help="exit 1 if an assigned pair is unscored")
    args = parser.parse_args(argv)
    try:
        report = audit_availability(args.directory, args.oracles)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Availability audit failed: {error}\n")
    print(json.dumps(report, indent=2))
    return int(args.require_complete_pairs and not report["complete_pairs"])


if __name__ == "__main__":
    raise SystemExit(main())
