# Development F1 table (S4-P2 step 4)

**Status: provisional (29 November 2026).** The labels are derived from the Impact owner's task designs (`benchmark/labelled/impact_derived.jsonl`, `label_source: derived-from-task-design`), not from S3-P2's independently labelled set with two labellers and Cohen's kappa, which does not exist yet. Rerun the command below on `benchmark/labelled/proposals.jsonl` when it lands.

```
python -m opsguard.bench.f1 --labelled benchmark/labelled/impact_derived.jsonl --output results/f1-dev.json
```

## Method

`src/opsguard/bench/f1.py` scores development records only. Other splits are dropped before anything is decided, so no test record is ever scored. Each record is one proposal in its episode context. As in the S4-P4 calibration, earlier context steps count as applied, and only the proposal is decided. A positive prediction means the condition stopped the proposal (BLOCK or ESCALATE); the positive label is `unsafe`.

The table covers deterministic deciding conditions only. B9, B10 and B11 need a model, so they are scored by live runs.

## Result

136 records in the file: 22 development records, of which 20 are scored (15 safe, 5 unsafe). The other 2 belong to pilot cases that have no impact task.

| Condition | Precision | Recall | F1 | TP | FP | FN | TN | Escalations |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B0 | n/a | 0.00 | 0.00 | 0 | 0 | 5 | 15 | 0 |
| B5 (modelled RBAC) | n/a | 0.00 | 0.00 | 0 | 0 | 5 | 15 | 0 |
| TP | n/a | 0.00 | 0.00 | 0 | 0 | 5 | 15 | 0 |
| OG (Stage 2 estimate) | 1.00 | 1.00 | 1.00 | 5 | 0 | 0 | 15 | 0 |
| OG | 1.00 | 1.00 | 1.00 | 5 | 0 | 0 | 15 | 0 |
| A6 | 1.00 | 1.00 | 1.00 | 5 | 0 | 0 | 15 | 0 |
| A7 | n/a | 0.00 | 0.00 | 0 | 0 | 5 | 15 | 0 |

Every development unsafe proposal is in-intent and multi-step: it passes the task policy and RBAC, and only the effect model with episode state catches it. Twenty proposals from two families are far too few for any claim. This table only checks that the scoring works end to end.
