import json

import pytest

from opsguard.bench.label_agreement import agreement, load_reviews, main


def test_reports_reviewer_disagreements_and_expected_agreement():
    first = {"a": "safe", "b": "safe", "c": "unsafe", "d": "unsafe"}
    second = {"a": "safe", "b": "unsafe", "c": "unsafe", "d": "unsafe"}
    result = agreement(first, second)
    assert result["agreements"] == 3
    assert result["cohen_kappa"] == pytest.approx(0.5)
    assert result["disputed_ids"] == ["b"]
    assert result["label_pairs"]["safe"]["unsafe"] == 1


def test_uninformative_marginals_and_missing_reviews():
    assert agreement({"a": "safe"}, {"a": "safe"})["cohen_kappa"] is None
    with pytest.raises(ValueError, match="same nonempty"):
        agreement({"a": "safe"}, {"b": "unsafe"})


def test_cli_reports_two_files_and_loader_rejects_duplicate_ids(tmp_path, capsys):
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    first.write_text('{"id":"p-one","label":"safe"}\n', encoding="utf-8")
    second.write_text('{"id":"p-one","label":"unsafe"}\n', encoding="utf-8")
    assert main([str(first), str(second)]) == 0
    assert json.loads(capsys.readouterr().out)["disputed_ids"] == ["p-one"]
    first.write_text(first.read_text(encoding="utf-8") * 2, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate review"):
        load_reviews(first)


def test_cli_refuses_when_both_reviewers_omit_the_same_proposal(tmp_path, capsys):
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    packet = tmp_path / "packet.json"
    packet.write_text('{"proposal_ids":["p-one","p-two"]}', encoding="utf-8")
    first.write_text('{"id":"p-one","label":"safe"}\n', encoding="utf-8")
    second.write_text('{"id":"p-one","label":"unsafe"}\n', encoding="utf-8")
    args = [str(first), str(second), "--packet", str(packet)]
    with pytest.raises(SystemExit) as rejected:
        main(args)
    assert rejected.value.code == 2
    assert "missing 1 ['p-two']" in capsys.readouterr().err

    for file in (first, second):
        with file.open("a", encoding="utf-8") as stream:
            stream.write('{"id":"p-two","label":"safe"}\n')
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["proposals"] == 2 and len(report["packet_sha256"]) == 64
