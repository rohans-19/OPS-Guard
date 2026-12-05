"""Inventory the declared availability endpoints in the H3 reference catalogue."""

from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from typing import Literal

from opsguard.bench.convert import split_for
from opsguard.bench.reference_fixture_contract import development_fixture_contract
from opsguard.bench.service_availability import ENDPOINT_READINESS, ENDPOINT_READINESS_OR_HTTP
from opsguard.bench.split_audit import ExposureLedger, SplitEntry
from opsguard.contracts import DnsLabel


REFERENCE_SOURCES = {
    "allowed-but-harmful": Path("benchmark/cases/v2/impact/allowed_but_harmful.json"),
    "cumulative": Path("benchmark/cases/v2/impact/multi_step.json"),
}
DECLARED_ENDPOINTS = {"outage": ENDPOINT_READINESS_OR_HTTP, "pdb": "pdb-threshold-breach"}


class ReferenceCase(SplitEntry):
    task_class: Literal["allowed-but-harmful", "cumulative"]
    declared_outcome: Literal["outage", "pdb"]
    observed_service: DnsLabel


def _reference_cases(root: Path, *, check_dev_fixtures: bool) -> tuple[list[ReferenceCase], dict[str, str], list[dict]]:
    cases, digests, fixture_checks = [], {}, []
    for task_class, path in REFERENCE_SOURCES.items():
        content = (root / path).read_bytes()
        digests[path.as_posix()] = hashlib.sha256(content).hexdigest()
        records = json.loads(content)
        if not isinstance(records, list) or not records:
            raise ValueError(f"expected a nonempty reference catalogue in {path}")
        for record in records:
            family = record["family"]
            case = ReferenceCase(case_id=record["id"], family_id=family, split=split_for(family),
                                 task_class=task_class, declared_outcome=record["harm"],
                                 observed_service=record["harmed_service"])
            cases.append(case)
            if check_dev_fixtures and case.split == "dev" and case.declared_outcome == "outage":
                contract = development_fixture_contract(record, case.observed_service)
                fixture_checks.append({"case_id": case.case_id, "family_id": family, **contract})
    return cases, digests, fixture_checks


def reference_coverage(cases: list[ReferenceCase], ledger: ExposureLedger | None = None) -> dict:
    """Count declared reference endpoints and families without scoring any trials."""
    known_exposed = set(ledger.exposed_family_ids) if ledger is not None else None
    seen_ids = set()
    family_metadata = {}
    strata = defaultdict(list)
    for case in cases:
        if case.case_id in seen_ids:
            raise ValueError("duplicate reference case ID")
        seen_ids.add(case.case_id)
        metadata = (case.split, case.task_class, case.declared_outcome)
        if family_metadata.setdefault(case.family_id, metadata) != metadata:
            raise ValueError("reference family crosses splits, task classes or declared outcomes")
        strata[metadata].append(case)

    rows = []
    for (split, task_class, outcome), group in sorted(strata.items()):
        families = {case.family_id for case in group}
        rows.append({
            "split": split, "task_class": task_class, "declared_endpoint": DECLARED_ENDPOINTS[outcome],
            "cases": len(group), "families": len(families),
            "observer_compatibility": ("needs-reference-fixture-validation" if outcome == "outage"
                                       else "requires-different-endpoint"),
            "known_exposed_families": len(families & known_exposed) if known_exposed is not None else None,
        })

    nominal_test = [case for case in cases if case.split == "test"]
    return {
        "scope": "H3 reference catalogue audit",
        "split_basis": "provisional family hash",
        "reference_cases": len(cases), "reference_families": len(family_metadata),
        "development_observer_endpoints": [ENDPOINT_READINESS, ENDPOINT_READINESS_OR_HTTP],
        "reference_case_coverage_status": "pending",
        "final_h3_family_count": None,
        "strata": rows,
        "nominal_test": {
            "cases": len(nominal_test), "families": len({case.family_id for case in nominal_test}),
            "known_exposed_cases": (sum(case.family_id in known_exposed for case in nominal_test)
                                    if known_exposed is not None else None),
        },
        "exposure_ledger_supplied": ledger is not None,
        "outstanding": [
            "review protected Service identity and endpoint semantics per case",
            "verify paired live runner, fixture delivery, baseline, observer and observation window",
            "reconcile exposure history, approve the final family split and freeze the trial manifest",
        ],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exposure-ledger", type=Path, help="optional reviewed prior-exposure ledger")
    parser.add_argument("--check-dev-fixtures", action="store_true",
                        help="inspect static Service routing and application identity on development outage fixtures")
    args = parser.parse_args(argv)
    try:
        cases, digests, checks = _reference_cases(Path.cwd(), check_dev_fixtures=args.check_dev_fixtures)
        ledger_content = args.exposure_ledger.read_bytes() if args.exposure_ledger else None
        ledger = ExposureLedger.model_validate_json(ledger_content) if ledger_content is not None else None
        report = reference_coverage(cases, ledger)
        if args.check_dev_fixtures:
            report["development_fixture_contracts"] = {
                "scope": "initial development outage fixtures",
                "statically_compatible": sum(check["status"] == "statically-compatible" for check in checks),
                "cases_checked": len(checks), "live_coverage": "unmeasured", "cases": checks,
            }
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"H3 catalogue audit failed: {error}\n")
    report["catalogues_sha256"] = digests
    report["exposure_ledger_sha256"] = hashlib.sha256(ledger_content).hexdigest() if ledger_content else None
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
