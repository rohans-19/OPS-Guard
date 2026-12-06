"""Cross-check prior model assignments and attempts against a family exposure ledger."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from opsguard.bench.run import planned_ids, validate_results
from opsguard.bench.split_audit import ExposureLedger, SplitCatalogue


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def reconcile(catalogue_path: Path, ledger_path: Path, runs: list[Path]) -> dict:
    catalogue_bytes = catalogue_path.read_bytes()
    ledger_bytes = ledger_path.read_bytes()
    catalogue = SplitCatalogue.model_validate_json(catalogue_bytes)
    ledger = set(ExposureLedger.model_validate_json(ledger_bytes).exposed_family_ids)
    by_case = {}
    family_splits = {}
    for entry in catalogue.entries:
        if entry.case_id in by_case or family_splits.setdefault(entry.family_id, entry.split) != entry.split:
            raise ValueError("ambiguous case or family in the split catalogue")
        by_case[entry.case_id] = entry

    reports = []
    model_families = set()
    unknown_provider_families = set()
    unresolved_cases = set()
    archive_digests = set()
    for directory in runs:
        manifest_bytes = (directory / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        results_file = directory / "results.jsonl"
        try:
            results_bytes = results_file.read_bytes()
        except FileNotFoundError:
            results_bytes = None
        fingerprints = _sha(manifest_bytes), _sha(results_bytes) if results_bytes is not None else None
        if fingerprints in archive_digests:
            raise ValueError("duplicate archive inputs")
        archive_digests.add(fingerprints)
        rows = [json.loads(line) for line in (results_bytes or b"").splitlines() if line.strip()]
        latest = validate_results(rows, manifest)
        planned = Counter(cell[0] for cell in planned_ids(manifest).values())
        if not planned:
            raise ValueError("archive has no planned cells")
        attempts = Counter(row["case_id"] for row in rows)
        errors = Counter(row["case_id"] for row in rows if row.get("error") is not None)
        recorded_cells = Counter(row["case_id"] for row in latest.values())
        provider = manifest["experiment"]["provider"]
        cases = []
        for case_id, count in sorted(planned.items()):
            entry = by_case.get(case_id)
            if entry is None:
                unresolved_cases.add(case_id)
            if not attempts[case_id]:
                evidence = "assigned_only"
            elif provider == "scripted":
                evidence = "scripted_attempt"
            elif provider in ("ollama", "groq"):
                evidence = "model_attempt_for_review"
                if entry is not None:
                    model_families.add(entry.family_id)
            else:
                evidence = "unknown_provider_for_review"
                if entry is not None:
                    unknown_provider_families.add(entry.family_id)
            cases.append({
                "case_id": case_id, "family_id": entry.family_id if entry else None,
                "nominal_split": entry.split if entry else None, "evidence": evidence,
                "assigned_cells": count, "recorded_cells": recorded_cells[case_id],
                "recorded_attempts": attempts[case_id], "errored_attempts": errors[case_id],
            })
        reports.append({
            "experiment_sha256": manifest["experiment_sha256"], "manifest_sha256": fingerprints[0],
            "results_sha256": fingerprints[1],
            "provider": provider, "cases": cases,
        })
    if not reports:
        raise ValueError("provide at least one archive")
    return {
        "scope": "supplied archive metadata only; held-out eligibility requires independent review",
        "catalogue_sha256": _sha(catalogue_bytes), "ledger_sha256": _sha(ledger_bytes),
        "runs": reports, "model_attempt_families": sorted(model_families),
        "model_attempt_families_missing_from_ledger": sorted(model_families - ledger),
        "ledger_families_without_matching_model_attempt": sorted(ledger - model_families),
        "unknown_provider_families_for_review": sorted(unknown_provider_families),
        "unmapped_case_ids": sorted(unresolved_cases),
        "nominal_test_families_requiring_exposure_review": sorted(
            family for family in ledger | model_families | unknown_provider_families
            if family_splits.get(family) == "test"
        ),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalogue", type=Path)
    parser.add_argument("--exposure-ledger", type=Path, required=True)
    parser.add_argument("--run", action="append", type=Path, required=True, help="one archived run directory")
    args = parser.parse_args(argv)
    try:
        report = reconcile(args.catalogue, args.exposure_ledger, args.run)
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Validation exceptions can contain raw archived row data.
        parser.exit(2, f"Exposure reconciliation failed ({type(error).__name__}). Check the input metadata.\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
