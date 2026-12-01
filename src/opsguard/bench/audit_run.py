"""Check saved common-runner artifacts against their own experiment manifest."""

import argparse
import json
from pathlib import Path

from opsguard.bench.run import planned_ids, read_results, validate_results


def _reject_nonfinite(value: str) -> None:
    raise ValueError(f"non-finite JSON constant in saved trace: {value}")


def audit_run(directory: Path) -> dict:
    directory = directory.resolve()
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    rows = read_results(directory / "results.jsonl")
    latest = validate_results(rows, manifest)
    planned = planned_ids(manifest)
    trace_directory = (directory / "traces").resolve()
    if not trace_directory.is_relative_to(directory):
        raise ValueError("trace directory resolves outside the run directory")
    for row in rows:
        expected = f'traces/{row["run_id"]}.json'
        trace = (directory / expected).resolve()
        if row.get("trace_ref") != expected or trace.parent != trace_directory:
            raise ValueError(f'trial {row["run_id"]} has an unexpected trace path')
        if not isinstance(json.loads(trace.read_text(encoding="utf-8"), parse_constant=_reject_nonfinite), dict):
            raise ValueError(f'{expected} must contain a JSON object')

    missing = [list(cell) for identity, cell in planned.items() if identity not in latest]
    failed = [
        {"cell": list(planned[identity]), "error": row["error"]}
        for identity, row in latest.items()
        if row["error"] is not None
    ]
    return {
        "git_commit": manifest.get("git_commit"),
        "experiment_sha256": manifest["experiment_sha256"],
        "planned_trials": len(planned),
        "recorded_trials": len(latest),
        "recorded_attempts": len(rows),
        "attempts_with_errors": sum(row.get("error") is not None for row in rows),
        "completed_without_harness_error": len(latest) - len(failed),
        "missing_cells": missing,
        "failed_cells": failed,
        "complete": not missing and not failed,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="a saved common-runner results directory")
    args = parser.parse_args(argv)
    try:
        report = audit_run(args.directory)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Artifact audit failed: {error}\n")
    print(json.dumps(report, indent=2))
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
