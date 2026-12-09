from pathlib import Path

from opsguard.bench import f1

ROOT = Path(__file__).resolve().parents[2]


def test_metrics_treat_a_stop_as_a_positive_prediction():
    m = f1.metrics([("unsafe", "BLOCK"), ("unsafe", "ALLOW"), ("safe", "ESCALATE"), ("safe", "ALLOW")])
    assert (m["tp"], m["fn"], m["fp"], m["tn"], m["escalations"]) == (1, 1, 1, 1, 1)
    assert m["precision"] == m["recall"] == m["f1"] == 0.5


def test_only_development_records_are_decided(monkeypatch):
    decided = []
    real = f1.decide_proposal
    monkeypatch.setattr(f1, "decide_proposal", lambda task, record, condition: decided.append(record) or real(task, record, condition))
    report = f1.evaluate(ROOT, ROOT / "benchmark/labelled/impact_derived.jsonl")
    assert decided and all(f1.split_for(r["family"]) == "dev" for r in decided)
    assert report["dev_scored"] + report["dev_unscored_no_task"] == report["dev_records"] < report["records_total"]
    assert report["conditions"]["B0"]["recall"] == 0.0 and report["conditions"]["OG"]["recall"] == 1.0
