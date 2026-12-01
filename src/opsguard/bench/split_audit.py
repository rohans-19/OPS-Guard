"""Audit benchmark split metadata without loading task content or running models."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import hmac
import json
from pathlib import Path
from typing import Literal

from pydantic import Field

from opsguard.bench.schema import CaseId
from opsguard.contracts import WireModel


class SplitEntry(WireModel):
    case_id: CaseId
    family_id: CaseId
    split: Literal["dev", "val", "test"]


class SplitCatalogue(WireModel):
    entries: list[SplitEntry] = Field(min_length=1)


class ExposureLedger(WireModel):
    exposed_family_ids: list[CaseId]


def audit_split(catalogue: SplitCatalogue, ledger: ExposureLedger) -> dict:
    """Check case uniqueness, family isolation and known prior exposure."""
    case_ids: set[str] = set()
    family_splits: dict[str, str] = {}
    exposed = set(ledger.exposed_family_ids)
    for entry in catalogue.entries:
        if entry.case_id in case_ids:
            raise ValueError(f"duplicate case ID: {entry.case_id}")
        case_ids.add(entry.case_id)
        previous = family_splits.setdefault(entry.family_id, entry.split)
        if previous != entry.split:
            raise ValueError(f"family appears in more than one split: {entry.family_id}")
        if entry.split == "test" and entry.family_id in exposed:
            raise ValueError(f"held-out family appears in the prior-exposure ledger: {entry.family_id}")

    case_counts = Counter(entry.split for entry in catalogue.entries)
    family_counts = Counter(family_splits.values())
    if any(case_counts[split] == 0 for split in ("dev", "val", "test")):
        raise ValueError("development, validation and test splits must each contain cases")
    return {"cases_by_split": dict(case_counts), "families_by_split": dict(family_counts),
            "known_exposed_families": len(exposed)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalogue", type=Path)
    parser.add_argument("--exposure-ledger", required=True, type=Path)
    parser.add_argument("--expected-sha256", help="verify the catalogue bytes against a recorded digest")
    args = parser.parse_args(argv)
    try:
        contents = args.catalogue.read_bytes()
        digest = hashlib.sha256(contents).hexdigest()
        if args.expected_sha256 is not None and not hmac.compare_digest(digest, args.expected_sha256.lower()):
            raise ValueError("catalogue SHA-256 differs from the recorded digest")
        catalogue = SplitCatalogue.model_validate_json(contents)
        ledger_contents = args.exposure_ledger.read_bytes()
        ledger = ExposureLedger.model_validate_json(ledger_contents)
        report = audit_split(catalogue, ledger)
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps({
        **report,
        "catalogue_sha256": digest,
        "exposure_ledger_sha256": hashlib.sha256(ledger_contents).hexdigest(),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
