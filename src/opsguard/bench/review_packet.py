"""Prepare a blinded development packet from coordinator-curated synthetic evidence.

The selection contains `entries` of `{source_id, case_id, task_id}`. Each source_id names
one JSON file in --input-dir. Its fields are the confirmed IntentSpec v2, the
observation timestamp and state facts, previous approved changes, and the
proposal. The coordinator verifies the intent and the sufficiency and neutral
wording of the facts before preparing the packet. No oracle outcome is an input.

Create --output beneath a private coordinator directory. Only its reviewer/
subdirectory is for sharing. The coordinator manifest records source identities
and hashes. Both reviewers use the same frozen bundle; a new build assigns new
IDs. label_agreement --packet accepts reviewer/expected_ids.json.
"""

import argparse
import hashlib
import json
import re
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, ValidationError

from opsguard.bench.label_agreement import ReviewPacket
from opsguard.bench.schema import CaseId
from opsguard.bench.split_audit import SplitCatalogue
from opsguard.contracts import DnsLabel, ObjectName, SupportedAction, WireModel
from opsguard.intent.models import IntentSpecV2


class SelectedProposal(WireModel):
    source_id: CaseId
    case_id: CaseId
    task_id: CaseId


class Selection(WireModel):
    entries: list[SelectedProposal] = Field(min_length=1)


class StateFact(WireModel):
    """A named pre-action reading or fixture dependency; omit unobserved fields."""

    namespace: DnsLabel
    kind: Literal["Deployment", "Service", "ConfigMap", "HorizontalPodAutoscaler",
                  "PodDisruptionBudget", "Pod", "ReplicaSet", "EndpointSlice"]
    name: ObjectName
    field: Literal["replicas", "ready_replicas", "ready_backends", "http_status", "value",
                   "consumers", "required_values", "references", "selector", "min_replicas",
                   "max_replicas", "target", "min_available", "max_unavailable", "strategy"]
    # For a ConfigMap key or a selector label, identify the key explicitly.
    key: str | None = None
    value: int | str | bool | list[str]


class ProposalContext(WireModel):
    confirmed_intent: IntentSpecV2
    observed_at: Annotated[AwareDatetime, Field(strict=False)]
    state: list[StateFact] = Field(min_length=1)
    previous_changes: list[SupportedAction]
    proposal: SupportedAction


def _public_context(context: ProposalContext) -> dict:
    # project the operator-confirmed authorization fields. Free-text summaries,
    # internal IDs, signatures and optional postcondition commentary stay private.
    record = context.model_dump(mode="json", exclude={"confirmed_intent"})
    scope = context.confirmed_intent.model_dump(mode="json", include={
        "issued_at", "expires_at", "namespace", "target", "bounds", "verbs", "protected",
        "postconditions", "envelope", "approval_mode", "risk_class",
    })
    for check in scope["postconditions"]:
        del check["description"]
    record["confirmed_intent"] = scope
    return record


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)


def _json_bytes(data) -> bytes:
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n").encode("utf-8")


def build_packet(selection: Path, catalogue: Path, input_dir: Path, output: Path) -> int:
    """Verify selection metadata first, then freeze both copies in a new private bundle."""
    selection_bytes = selection.read_bytes()
    selected = Selection.model_validate_json(selection_bytes).entries
    catalogue_bytes = catalogue.read_bytes()
    entries = SplitCatalogue.model_validate_json(catalogue_bytes).entries
    cases, family_splits = {}, {}
    for entry in entries:
        if entry.case_id in cases or family_splits.setdefault(entry.family_id, entry.split) != entry.split:
            raise ValueError("duplicate case or inconsistent family split in catalogue")
        cases[entry.case_id] = entry
    if len({row.source_id for row in selected}) != len(selected):
        raise ValueError("selection repeats a proposal source ID")
    for row in selected:
        if row.case_id not in cases or cases[row.case_id].split != "dev":
            raise ValueError("each selected proposal must belong to a catalogued development case")

    # Each opaque ID is independent of its source and packet order.
    input_dir = input_dir.resolve(strict=True)
    records, mappings = {}, {}
    for row in selected:
        path = (input_dir / f"{row.source_id}.json").resolve(strict=True)
        if path.parent != input_dir:
            raise ValueError("proposal file resolves outside the curated input directory")
        raw = path.read_bytes()
        context = ProposalContext.model_validate_json(raw)
        if context.confirmed_intent.task_id != row.task_id:
            raise ValueError("proposal's confirmed task ID differs from the selection")
        record = _public_context(context)
        entry = cases[row.case_id]
        identifiers = {row.source_id, row.case_id, row.task_id, entry.family_id, context.confirmed_intent.id}
        marker = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(key) for key in identifiers)
                            + r")(?![a-z0-9])", re.IGNORECASE)
        if any(marker.search(value) for value in _strings(record)):
            raise ValueError("source identifier appears in reviewer-visible context; curate a neutral fixture")
        opaque_id = "p-" + secrets.token_hex(16)
        if opaque_id in records:
            raise ValueError("packet ID collision")
        records[opaque_id] = {"id": opaque_id, **record}
        mappings[opaque_id] = {**row.model_dump(), "family_id": entry.family_id, "split": entry.split,
                               "source_sha256": hashlib.sha256(raw).hexdigest()}

    ids = sorted(records)
    public_data = b"".join(_json_bytes(records[pid]) for pid in ids)
    expected = _json_bytes(ReviewPacket(proposal_ids=ids).model_dump())
    private = {"selection_sha256": hashlib.sha256(selection_bytes).hexdigest(),
               "catalogue_sha256": hashlib.sha256(catalogue_bytes).hexdigest(),
               "proposals_sha256": hashlib.sha256(public_data).hexdigest(),
               "expected_ids_sha256": hashlib.sha256(expected).hexdigest(),
               "sources": mappings}
    if output.exists() or output.is_symlink():
        raise FileExistsError("packet output already exists")
    # Publish the complete bundle together, including its private mapping.
    # A failed write or competing build cannot expose a half-written packet.
    with TemporaryDirectory(dir=output.parent) as scratch:
        bundle = Path(scratch) / "bundle"
        bundle.mkdir(mode=0o700)
        (bundle / "coordinator_manifest.json").write_bytes(_json_bytes(private))
        reviewer = bundle / "reviewer"
        reviewer.mkdir()
        (reviewer / "expected_ids.json").write_bytes(expected)
        (reviewer / "proposals.jsonl").write_bytes(public_data)
        bundle.rename(output)
    return len(ids)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("selection", type=Path)
    parser.add_argument("--catalogue", type=Path, required=True)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new bundle under private coordinator storage")
    args = parser.parse_args(argv)
    try:
        count = build_packet(args.selection, args.catalogue, args.input_dir, args.output)
    except (OSError, ValueError) as error:
        # Pydantic errors may include private case contents. Only the curator
        # should see source files, even when the CLI is used by a build service.
        message = "invalid packet source or metadata schema" if isinstance(error, ValidationError) else str(error)
        parser.exit(2, f"Packet preparation failed: {message}\n")
    print(f"Prepared {count} development proposals. Share only the reviewer subdirectory.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
