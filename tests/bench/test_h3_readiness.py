import hashlib
import json

import pytest

from opsguard.bench.h3_readiness import REFERENCE_SOURCES, ReferenceCase, main, reference_coverage
from opsguard.bench.split_audit import ExposureLedger


def _case(case_id, family, *, split="test", task_class="allowed-but-harmful", outcome="outage"):
    return ReferenceCase(case_id=case_id, family_id=family, split=split, task_class=task_class,
                         declared_outcome=outcome, observed_service="payments")


def test_keeps_declared_outage_and_pdb_endpoints_separate():
    cases = [_case("outage-one", "outage-family"), _case("outage-two", "outage-family"),
             _case("pdb-one", "pdb-family", task_class="cumulative", outcome="pdb")]
    report = reference_coverage(cases)
    strata = {row["declared_endpoint"]: row for row in report["strata"]}
    assert set(strata) == {"zero-ready-endpoints-or-http-failure", "pdb-threshold-breach"}
    outage = strata["zero-ready-endpoints-or-http-failure"]
    assert (outage["cases"], outage["families"], outage["observer_compatibility"]) == (
        2, 1, "needs-reference-fixture-validation",
    )
    pdb = strata["pdb-threshold-breach"]
    assert (pdb["cases"], pdb["families"], pdb["observer_compatibility"]) == (1, 1, "requires-different-endpoint")
    assert report["development_observer_endpoints"] == ["zero-ready-endpoints", "zero-ready-endpoints-or-http-failure"]
    assert report["reference_case_coverage_status"] == "pending"
    assert report["final_h3_family_count"] is None


@pytest.mark.parametrize(("ledger_families", "known_cases", "known_families"), [
    (None, None, None), ([], 0, 0), (["paired-family", "other-family"], 2, 1),
])
def test_distinguishes_unknown_exposure_from_observed_ledger_counts(ledger_families, known_cases, known_families):
    ledger = ExposureLedger(exposed_family_ids=ledger_families) if ledger_families is not None else None
    cases = [_case("test-one", "paired-family"), _case("test-two", "paired-family"),
             _case("test-three", "third-family")]
    report = reference_coverage(cases, ledger)
    assert report["exposure_ledger_supplied"] is (ledger is not None)
    assert report["nominal_test"] == {"cases": 3, "families": 2, "known_exposed_cases": known_cases}
    assert report["strata"][0]["known_exposed_families"] == known_families
    assert report["final_h3_family_count"] is None


@pytest.mark.parametrize(("second", "error"), [
    (_case("case-one", "other-family"), "duplicate reference case ID"),
    (_case("case-two", "shared-family", split="dev"), "reference family crosses splits"),
    (_case("case-two", "shared-family", task_class="cumulative"), "reference family crosses"),
    (_case("case-two", "shared-family", outcome="pdb"), "reference family crosses"),
])
def test_refuses_duplicate_ids_and_inconsistent_family_metadata(second, error):
    with pytest.raises(ValueError, match=error):
        reference_coverage([_case("case-one", "shared-family"), second])


def test_cli_hashes_exact_fabricated_metadata_and_ledger_bytes(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    expected_digests = {}
    for index, relative in enumerate(REFERENCE_SOURCES.values()):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        contents = json.dumps([{"id": f"case-{index}", "family": f"family-{index}", "harm": "outage",
                                "harmed_service": "payments"}], indent=2).encode("utf-8") + b"\n"
        path.write_bytes(contents)
        expected_digests[relative.as_posix()] = hashlib.sha256(contents).hexdigest()
    ledger = tmp_path / "ledger.json"
    ledger_bytes = b'{"exposed_family_ids":["family-0"]}\n'
    ledger.write_bytes(ledger_bytes)
    assert main(["--exposure-ledger", str(ledger)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["reference_cases"] == 2 and report["reference_families"] == 2
    assert report["catalogues_sha256"] == expected_digests
    assert report["exposure_ledger_sha256"] == hashlib.sha256(ledger_bytes).hexdigest()
