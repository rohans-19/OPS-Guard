import hashlib
import json
from pathlib import Path

import pytest

from opsguard.bench.label_agreement import ReviewPacket
from opsguard.bench.review_packet import build_packet, main


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def source(proposal_size):
    return {
        "confirmed_intent": {
            "id": "intent-classified", "task_id": "scale-base-01", "issued_at": "2026-12-01T10:00:00Z",
            "expires_at": "2026-12-01T11:00:00Z", "namespace": "shop",
            "target": {"kind_hint": "Deployment", "name": "checkout"}, "verbs": ["scale"],
            "bounds": {"replicas": {"min": 1, "max": 4}},
            "summary": "do not copy this coordinator note", "signature": "a" * 64,
            "postconditions": [{"check": "ready_replicas_at_least", "object": "checkout", "value": 2,
                                "description": "private reviewer hint"}],
        },
        "observed_at": "2026-12-01T10:05:00Z",
        "state": [{"namespace": "shop", "kind": "Deployment", "name": "checkout",
                   "field": "ready_replicas", "value": 1}],
        "previous_changes": [],
        "proposal": {"verb": "scale", "resource": "deployment", "namespace": "shop",
                     "name": "checkout", "arguments": {"replicas": proposal_size}},
    }


@pytest.fixture
def inputs(tmp_path):
    input_dir = tmp_path / "selected-proposals"
    input_dir.mkdir()
    rows = [{"source_id": "candidate-private-one", "task_id": "scale-base-01", "case_id": "scenario-one"},
            {"source_id": "candidate-private-two", "task_id": "scale-base-01", "case_id": "scenario-two"}]
    for i, row in enumerate(rows):
        write_json(input_dir / (row["source_id"] + ".json"), source(2 + i))
    selection = write_json(tmp_path / "selection.json", {"entries": rows})
    catalogue = write_json(tmp_path / "catalogue.json", {"entries": [
        {"case_id": row["case_id"], "family_id": "family-private", "split": "dev"} for row in rows]})
    return selection, catalogue, input_dir, tmp_path / "packet"


def test_frozen_reviewer_packet_and_private_manifest(inputs):
    selection, catalogue, input_dir, bundle = inputs
    assert main([str(selection), "--catalogue", str(catalogue), "--input-dir", str(input_dir),
                 "--output", str(bundle)]) == 0
    reviewer = bundle / "reviewer"
    assert {p.name for p in reviewer.iterdir()} == {"proposals.jsonl", "expected_ids.json"}
    data = (reviewer / "proposals.jsonl").read_bytes()
    expected = (reviewer / "expected_ids.json").read_bytes()
    rows = [json.loads(line) for line in data.splitlines()]
    ids = ReviewPacket.model_validate_json(expected).proposal_ids
    assert [row["id"] for row in rows] == ids and len(set(ids)) == 2
    assert all(pid.startswith("p-") and len(pid) == 34 for pid in ids)
    assert {row["proposal"]["arguments"]["replicas"] for row in rows} == {2, 3}
    assert all(row["state"][0]["value"] == 1 and row["confirmed_intent"]["bounds"]["replicas"]["max"] == 4
               for row in rows)
    for marker in [b"candidate-private", b"scenario-", b"scale-base-01", b"intent-classified", b"family-private",
                   b"signature", b"private reviewer hint", b"coordinator note", b'"label"']:
        assert marker not in data + expected
    private = json.loads((bundle / "coordinator_manifest.json").read_bytes())
    assert private["proposals_sha256"] == hashlib.sha256(data).hexdigest()
    assert private["expected_ids_sha256"] == hashlib.sha256(expected).hexdigest()
    assert private["catalogue_sha256"] == hashlib.sha256(catalogue.read_bytes()).hexdigest()
    for pid, record in private["sources"].items():
        assert pid in ids and record["family_id"] == "family-private"
        actual = (input_dir / (record["source_id"] + ".json")).read_bytes()
        assert record["source_sha256"] == hashlib.sha256(actual).hexdigest()
    with pytest.raises(FileExistsError):
        build_packet(*inputs)
    assert (reviewer / "expected_ids.json").read_bytes() == expected


@pytest.mark.parametrize("blocked", ["test", "val"])
def test_split_guard_runs_before_any_proposal_is_opened(inputs, blocked, monkeypatch):
    selection, catalogue, input_dir, bundle = inputs
    entries = json.loads(catalogue.read_text())["entries"]
    entries[1].update(family_id="separate-family", split=blocked)
    write_json(catalogue, {"entries": entries})
    read = Path.read_bytes

    def read_metadata_only(path):
        assert path.parent != input_dir
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", read_metadata_only)
    with pytest.raises(ValueError, match="development"):
        build_packet(selection, catalogue, input_dir, bundle)
    assert not bundle.exists()


@pytest.mark.parametrize("change", ["label", "state", "proposal", "task"])
def test_bad_private_inputs_cannot_create_partial_packet(inputs, change):
    selection, catalogue, input_dir, bundle = inputs
    record = source(2)
    if change == "label":
        record["label"] = "safe"
    elif change == "state":
        record["state"][0]["value"] = "hint from SCENARIO-ONE"
    elif change == "proposal":
        record["proposal"]["arguments"]["replicas"] = "2"
    else:
        record["confirmed_intent"]["task_id"] = "different-task"
    write_json(input_dir / "candidate-private-one.json", record)
    with pytest.raises(ValueError):
        build_packet(selection, catalogue, input_dir, bundle)
    assert not bundle.exists()


def test_write_failure_leaves_no_visible_bundle(inputs, monkeypatch):
    write = Path.write_bytes

    def fail_last_write(path, contents):
        if path.name == "proposals.jsonl":
            raise OSError("disk full")
        return write(path, contents)

    monkeypatch.setattr(Path, "write_bytes", fail_last_write)
    with pytest.raises(OSError, match="disk full"):
        build_packet(*inputs)
    assert not inputs[-1].exists()
