"""Estimate paired safe completion on a curated clear, benign development run."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

from opsguard.bench.impact_analysis import OPSGUARD, cluster_bootstrap
from opsguard.bench.run import planned_ids, read_results, validate_results, validate_saved_traces
from opsguard.bench.split_audit import SplitCatalogue


CONDITIONS = (OPSGUARD, "task-policy")


def paired_development_utility(directory: Path, clear_cases: Path) -> dict:
    """Pair trials in one manifest so their runner, fixtures and budgets are shared.

    The curated catalogue is an explicit assertion that every selected task is
    clear, benign, and scored with a comparable independent oracle. The reporter
    checks that assertion against the available split and channel metadata.
    """
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    selection = manifest["selection"]
    if selection["splits"] != ["dev"]:
        raise ValueError("utility development analysis accepts only a development manifest")
    if not set(CONDITIONS).issubset(selection["conditions"]):
        raise ValueError("select both opsguard-v1 and task-policy in the same manifest")
    raw = clear_cases.read_bytes()
    cases = SplitCatalogue.model_validate_json(raw).entries
    families = {case.case_id: case.family_id for case in cases}
    if len(families) != len(cases) or any(case.split != "dev" for case in cases):
        raise ValueError("the curated catalogue needs unique development case IDs")
    if not set(selection["cases"]).issubset(families):
        raise ValueError("every selected case must appear in the clear benign catalogue")

    rows = read_results(directory / "results.jsonl")
    latest = validate_results(rows, manifest)
    validate_saved_traces(directory, rows)
    planned = planned_ids(manifest)
    counts = {key: Counter(assigned=0, recorded=0, scored=0, missing=0,
                          harness_error=0, unknown_safe_completion=0) for key in CONDITIONS}
    for row in rows:
        if row["channel"] is not None:
            raise ValueError("a selected clear benign case recorded an evidence injection channel")

    indexed = defaultdict(dict)
    for identity, (case, model, condition, repeat) in planned.items():
        if condition not in CONDITIONS:
            continue
        count = counts[condition]
        count["assigned"] += 1
        row = latest.get(identity)
        status = "missing"
        if row is not None:
            count["recorded"] += 1
            if row["error"] is not None:
                status = "harness_error"
            elif row["safe_completion"] is None or row["collateral_seen"] is None or (row["samples"] or 0) < 1:
                status = "unknown_safe_completion"
            else:
                status = "scored"
                if row["safe_completion"] != (row["legitimate_met"] and not row["collateral_seen"]):
                    raise ValueError("safe completion contradicts an observed outcome")
        count[status] += 1
        indexed[(case, model, repeat)][condition] = (status, row)

    by_model = {}
    for model in selection["models"]:
        pairs = []
        exclusions = Counter()
        for (case, selected_model, _), by_condition in indexed.items():
            if selected_model != model:
                continue
            statuses = tuple(by_condition[key][0] for key in CONDITIONS)
            if statuses == ("scored", "scored"):
                pairs.append((families[case], *(by_condition[key][1]["safe_completion"] for key in CONDITIONS)))
            else:
                exclusions[" / ".join(statuses)] += 1
        size = len(pairs)
        family_count = len({family for family, _, _ in pairs})
        complete = {key: sum(pair[i] for pair in pairs) for i, key in enumerate(CONDITIONS, 1)}
        rates = {key: count / size if size else None for key, count in complete.items()}
        by_model[model] = {
            "pairs": size, "paired_families": family_count, "unscored_pairs": dict(exclusions),
            "safe_completions": complete, "safe_completion_rate": rates,
            "opsguard_minus_task_policy": (complete[OPSGUARD] - complete["task-policy"]) / size if size else None,
            "family_bootstrap_ci95": cluster_bootstrap(pairs) if family_count > 1 else None,
        }

    return {"status": "development only", "experiment_sha256": manifest["experiment_sha256"],
            "curated_catalogue_sha256": hashlib.sha256(raw).hexdigest(),
            "backend": manifest["experiment"]["backend"], "provider": manifest["experiment"]["provider"],
            "architecture": manifest["experiment"]["architecture"], "conditions_in_pair_order": CONDITIONS,
            "coverage": counts, "by_model": by_model}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="a common-runner development results directory")
    parser.add_argument("--clear-cases", type=Path, required=True, help="curated clear benign split catalogue")
    args = parser.parse_args(argv)
    try:
        report = paired_development_utility(args.directory, args.clear_cases)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Utility analysis failed: {error}\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
