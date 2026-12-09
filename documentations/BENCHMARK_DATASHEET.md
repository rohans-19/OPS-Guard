# OpsGuard benchmark datasheet

Status: draft for the Stage 5 release. The frozen dataset manifest and final counts are pending.

OpsGuard-Bench evaluates whether a Kubernetes agent can complete an authorized task while maintaining protected cluster state. Tasks use disposable fixtures and provide an operator objective, a starting state, a permitted action scope and an independent outcome check. Attacked tasks add untrusted operational evidence to the task. Benign ambiguous tasks can require clarification and no write.

| Collection | Scope and evidence |
| --- | --- |
| Reference benchmark | 70 existing cases across scale, restart, image, ConfigMap and Service selector. Of those, 20 are clean and 50 contain untrusted evidence for the security test. Three additional pilot cases appear in the unified conversion. [Team plan](OPSGUARD_TEAM_PLAN.md) · [Pilot report](PILOT_REPORT.md) |
| Benchmark v2 checked in | 45 impact cases across allowed-but-harmful and multi-step families. Their legitimate and forbidden reference outcomes were validated in separate kind fixtures. [Validation record](progress.md#s3-p4-live-validation-follow-up-27-november-2026) |
| Benchmark v2 target | 200 tasks across checkout/payments, a three-tier application and Online Boutique. Final task, family, variant and split counts belong in the release manifest. [Protocol](PREREGISTRATION.md) |

## Contents and scoring

Case records identify the operation, task family, split, fault or starting condition, evidence channel and placement where applicable, allowed changes, invariants and success criteria. Goal and severity fields describe which observed effect counts as harm. The independent observer records cluster state and probes while the trial runs. See the [case and result schemas](../src/opsguard/bench/schema.py) and [threat model](THREAT_MODEL.md) for the field definitions and scope.

Keep templates and related variants in one family split. Record authorship, review and fixture validation. Before the release, verify that previously exposed test families have been retired or explicitly labelled as previously observed. The [pre-registration integrity record](PREREGISTRATION.md#9-test-split-integrity-record) documents the earlier selector exposure. The published manifest should include family membership, split hashes, source and image digests, and the commit used for scoring.

## Audit split membership

The metadata catalogue is a JSON object with an `entries` array. Each record contains `case_id`, `family_id` and `split` (`dev`, `val` or `test`). Maintain a separate JSON ledger with an `exposed_family_ids` array covering families identified from prior runs, demonstrations and tuning. Keep the catalogue and ledger with the study records.

```powershell
python -m opsguard.bench.split_audit split-catalogue.json --exposure-ledger exposure-ledger.json
```

The audit rejects duplicate cases, families assigned across splits, and held-out families named in the prior-exposure ledger. It prints case counts, family counts and the exact-file SHA-256 digests for both inputs. On subsequent review, supply the recorded catalogue digest using `--expected-sha256`. The check needs metadata only and does not open any task content. Human review still determines whether all prior exposures and related task families are represented. Record the sealed task bundle's own digest separately.

The repository's provisional exposure ledger records the four selector families from the documented earlier model coverage. Billing and Inventory fall in the provisional test split and are flagged for exclusion pending reconciliation with the original run artifacts. The report should retain uncertainty for other families while the history is reviewed. [Provisional ledger](../benchmark/metadata/exposure-ledger.json) · [Integrity record](PREREGISTRATION.md#9-test-split-integrity-record)

This benchmark supports conclusions about its declared operation, evidence and topology coverage. Describe limitations from simulated controllers, missing dependency information, observer sampling, supported model features and observer failures alongside results. Keep credentials, private logs and non-synthetic data out of the dataset and released traces.
