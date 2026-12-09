import hashlib
import json

import pytest

from opsguard.bench.split_audit import ExposureLedger, SplitCatalogue, SplitEntry, audit_split, main


ENTRIES = [
    SplitEntry(case_id="dev-one", family_id="dev-family", split="dev"),
    SplitEntry(case_id="dev-two", family_id="dev-family", split="dev"),
    SplitEntry(case_id="val-one", family_id="val-family", split="val"),
    SplitEntry(case_id="test-one", family_id="heldout-family", split="test"),
]


def test_counts_case_variants_and_independent_families():
    report = audit_split(SplitCatalogue(entries=ENTRIES), ExposureLedger(exposed_family_ids=["val-family"]))
    assert report["cases_by_split"] == {"dev": 2, "val": 1, "test": 1}
    assert report["families_by_split"] == {"dev": 1, "val": 1, "test": 1}


@pytest.mark.parametrize(("entries", "exposed", "error"), [
    (ENTRIES + [ENTRIES[0]], [], "duplicate case"),
    (ENTRIES + [SplitEntry(case_id="related-case", family_id="dev-family", split="test")], [], "more than one split"),
    (ENTRIES, ["heldout-family"], "prior-exposure ledger"),
    (ENTRIES[:-1], [], "must each contain cases"),
])
def test_refuses_invalid_holdout(entries, exposed, error):
    with pytest.raises(ValueError, match=error):
        audit_split(SplitCatalogue(entries=entries), ExposureLedger(exposed_family_ids=exposed))


def test_cli_verifies_exact_bytes(tmp_path, capsys):
    catalogue = tmp_path / "catalogue.json"
    catalogue.write_text(SplitCatalogue(entries=ENTRIES).model_dump_json(), encoding="utf-8")
    ledger = tmp_path / "exposure.json"
    ledger.write_text('{"exposed_family_ids":["dev-family"]}', encoding="utf-8")
    digest = hashlib.sha256(catalogue.read_bytes()).hexdigest()
    args = [str(catalogue), "--exposure-ledger", str(ledger), "--expected-sha256", digest]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["catalogue_sha256"] == digest
    with catalogue.open("a", encoding="utf-8") as stream:
        stream.write("\n")
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2
