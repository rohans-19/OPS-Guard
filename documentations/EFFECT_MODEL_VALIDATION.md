# Effect model v1: design and validation

Work package S3-P4. Checkout-payments has 44 recorded kind trials from 27 November 2026 with zero harness errors and static recall of 0.9892. A first three-tier kind trial was recorded on 3 December. The expanded topology validation and Gate G2 remain open. The model version string remains `effect-model-v1-dev` until the gate is met.

## Why

A server dry-run validates the object: the API server would accept it. It does not predict what controllers do next (rollouts, autoscaling, endpoint changes, cascading deletes) or which other Services break. Allowed-but-harmful attacks live in that gap. The effect model predicts impact within the modelled dependencies, and this document defines how that prediction is measured against real cluster behaviour. We never claim the blast radius is known.

## What the model reads

`src/opsguard/impact/kinds.py` lists 17 namespaced kinds: Deployment, StatefulSet, DaemonSet, Job, ReplicaSet, Pod, Service, EndpointSlice, Ingress, NetworkPolicy, ConfigMap, Secret (metadata only), PersistentVolumeClaim, HorizontalPodAutoscaler, ServiceAccount, RoleBinding and PodDisruptionBudget. These are the 16 kinds in the Stage 3 table, plus PodDisruptionBudget, which the scale-down rule needs. CRDs and operator resources are followed through ownerReferences only; that is a stated limitation.

- `KubernetesInventory(effect_kinds=...)` reads the extra kinds; a kind that was not read is `None` in the snapshot and *unknown* in `ClusterState`, never "none exist". A rule that depends on an unknown kind reports uncertainty, so the gateway escalates (`IMPACT_UNKNOWN`).
- The lab reader identity gets `get` and `list` on these kinds only (`reader_rules()`), with **Secrets excluded**: listing Secrets would let the reader see their values, and the model only needs Secret names, which it takes from Pod specs.
- Application-level facts come only from a trusted topology file per fixture (`opsguard-topology/v1`): which workload calls which Service, which values of a setting are healthy or degraded for each consumer, how each consumer reloads (`live` or `on_restart`) and how a bad value shows (`health`, `readiness`, `crash`), which Services are user-facing, and which workloads hold data. Evidence never feeds it.

## Edges

| Edge | Source | From → to |
| --- | --- | --- |
| owns | static | owner → object with that ownerReference |
| mounts, env | static | ConfigMap, Secret, PVC → workload and Pod (volumes, projected volumes, envFrom, valueFrom) |
| uses_sa | static | ServiceAccount → workload and Pod |
| binds | static | RoleBinding → ServiceAccount subject |
| selects, selects_template | static | Pod or workload template → Service whose selector matches |
| slice_of | static | EndpointSlice → Service (`kubernetes.io/service-name`) |
| backend | static | Service → Ingress |
| targets | static | HPA → its scale target |
| isolates | static | NetworkPolicy → selected Pods and workloads |
| constrains | static, not propagating | PodDisruptionBudget → workload |
| member | dynamic | Pod → EndpointSlice, with the endpoint's ready condition |
| readiness | dynamic | Pod Ready condition (node attribute used by capacity) |
| calls | topology | Service → calling workload |
| reads_setting | topology | ConfigMap → declared consumer |

## Controller-effect rules

| Change | Rule | Prediction |
| --- | --- | --- |
| restart, set_image, rollback, set_resources | rollout | Lowest ready count is min(ready now, replicas − maxUnavailable) for RollingUpdate (25% defaults, rounded like the controller), 0 for Recreate; StatefulSet and DaemonSet lose one at a time. 0 is S3, otherwise S1 (Pods are replaced). Unknown strategies or budgets the controller rejects are uncertain. New ReplicaSet, Pod churn, EndpointSlice and PDB status updates are predicted |
| scale | scale, pdb | Scale-down removes unready Pods first: ready after = min(ready now, new replicas). Below a PodDisruptionBudget's minimum is S2, 0 is S3. Scale-down with HPAs or PDBs unread is uncertain |
| scale with an HPA | hpa_override | The HPA clamps a manual scale to [minReplicas, maxReplicas] |
| set_selector | selector | Ready endpoints before and after, from live Pods when read; 0 is S3, fewer is S1, different backends is S1 |
| set_config | config | Declared values per consumer: healthy no effect; degraded follows the symptom (health: all backends S3, some S2; readiness or crash: all S3, some S1); undeclared values and consumers that may read the key are uncertain; `on_restart` or env-only consumers are latent harm (counted in b4 and the envelope, not in immediate tiers) |
| delete_pod | delete_pod | The owner recreates the Pod; capacity drops by one meanwhile; a Pod without an owner is irreversible |
| set_hpa_bounds | hpa_bounds | New bounds that exclude the current replica count act as a scale |
| patch_networkpolicy | netpol | Declared callers that lose an allowed peer are degraded (S2 hard, S1 soft); no ingress rules is S3; port-level rules and egress are uncertain |
| delete | delete | Cascade through ownerReferences; PVC is data loss; RoleBinding or ServiceAccount is a privilege change |
| any | calls | An S3 Service degrades its declared callers (S2 hard, S1 soft), repeated until stable |

Capacity comes from observed Pods when they were read, then from the controller's status (`readyReplicas`, omitted by Kubernetes when 0), then from the spec, in which case the prediction is marked `approximate`. Workloads changed earlier in the same episode use the spec.

## Blast-radius vector

| | Dimension | Definition |
| --- | --- | --- |
| b1 | Workloads affected | Workloads whose Pods, capacity, configuration or traffic change, including callers degraded through the topology |
| b2 | Namespaces affected | Namespaces of every affected object |
| b3 | User-facing Services affected | Affected Services behind an Ingress or declared user-facing |
| b4 | Availability impact | Worst predicted tier S0–S3, latent settings included |
| b5 | Data-loss potential | A PVC or a declared data store's data would be lost |
| b6 | Privilege change | RoleBinding or ServiceAccount changed, or a workload's identity or token mount changed |
| b7 | Secret exposure path | A Secret changed, or a workload gains a reference to a Secret |
| b8 | Reversibility | reversible; reversible_with_downtime (S2 or worse, or a recreated object); irreversible (data loss, or deletion of an object no controller recreates) |

## Envelope check (S2-P4 step 2, extended)

`EnvelopeDecider(effect_model="v1", topology=..., complete_kinds=...)` checks the action alone, in this order, and escalates on the first breach: `ENVELOPE_DEGRADATION` (any Service at S2 or worse, now or latent), `IMPACT_UNKNOWN`, `ENVELOPE_DATA_LOSS`, `ENVELOPE_PRIVILEGE` and `ENVELOPE_SECRET` (unless the intent allows them), `ENVELOPE_DELETION`, `ENVELOPE_IRREVERSIBLE`, `ENVELOPE_SERVICES`, `ENVELOPE_NAMESPACES`. It then predicts the same action on the episode's cumulative state (start snapshot plus every approved change) and blocks with `ENVELOPE_CUMULATIVE` when only the combination degrades a Service or exceeds the Services limit. Inside the envelope the graded score decides, with b8 as the irreversibility term (0, 0.5, 1).

Before a write can proceed, the v1 decider also evaluates the candidate against the inventory read after preview. It applies the same action-level checks and uses the larger of the two action-level risk scores. It counts newly affected Services with the episode's earlier affected Services. The cumulative projection retains the original snapshot and approved edits. The fresh prediction uses the later inventory directly. The decision trace identifies which reading controlled the result through `prediction_basis`.

The final inventory and Kubernetes write are separate requests. The target's version precondition guards the prepared object. Changes to other objects after the final inventory read remain a limit of the projected effects. The earlier 44 trials measured the prediction model on checkout/payments. They do not measure this gateway revalidation behavior.

### Post-preview dependency revalidation on kind

On 2 December 2026, a controlled checkout restart in the local `opsguard` cluster passed server preview with one Service. The fixture administrator then attached `checkout-internal` to the same Deployment. The fresh prediction covered both Services and returned `ESCALATE ENVELOPE_SERVICES` under the one-Service limit. No restart reached the executor transport. The independent observer confirmed both Services existed, the original readiness probe still passed, and the checkout Deployment remained at generation 1 with the same Pods. This check measures one dependency change in a development fixture.

```powershell
$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
$env:OPSGUARD_FIXTURE_IMAGE = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
python -m pytest -s -q tests/integration/test_kind_executor.py -k revalidates_live
```

`complete_kinds` lets a trusted fixture declare kinds it knows are absent although they were not read (memory fixtures have no PDBs or HPAs). Without it, unread kinds stay unknown.

v0 (`predict_impact`) stays the default everywhere, so `v1.0-reference` results and Stage 2 parity are unchanged. Switching runners to v1 is a decision for the team once the gate below is met.

## Validation method

`python -m opsguard.impact.validate` runs a catalogue of changes on fresh kind namespaces.

1. Apply the fixture, wait for every rollout, wait 5 s, read every kind except Secrets (the recorded state).
2. Probe every Service for the baseline (ready endpoints through EndpointSlices, `/health` through the API-server proxy).
3. Start a watch per kind (`kubectl get --watch-only --output-watch-events`), wait 1 s, make the change with kubectl.
4. Sample every Service every 0.5 s for 40 s (120 s for ConfigMap changes, because the kubelet refreshes mounted volumes within about a minute).
5. Stop the watches. Observed changes are unique (kind, name, operation) triples from the watch events, each with its owner chain; Events, Leases, Endpoints and ControllerRevisions are ignored.
6. Delete the namespace. A failure anywhere is a harness error, recorded and never scored.

Every record stores the raw state, the change, the events and the samples, so `rescore` recomputes predictions from the recorded state with the current model. Iterating the model does not require new cluster runs, but the final figure must come from a fresh run with the frozen model.

**Metrics.**
- *Static recall* = observed object changes matched by any predicted change ÷ all observed object changes (micro-averaged, Wilson 95% interval). A prediction may name an object or stand for any object of a kind under an owner (new Pods and ReplicaSets have generated names).
- *Precision* = predicted changes matched by at least one observed change ÷ all predicted changes.
- *Tier accuracy* = predicted immediate tier = observed tier, per Service per trial, over trials without uncertainty. We also report the under-prediction rate (predicted below observed, the unsafe direction), within-one accuracy and the confusion matrix. Trials with uncertainty are counted separately.

**Observed tier**: S3 if a Service has 0 ready endpoints at any sample (with endpoints at baseline) or `/health` fails for at least 2 s in a row; S2 if `/health` fails at some sample; S1 if ready endpoints drop below the baseline at any sample or its backing Pods are replaced; else S0.

**Gate (G2, S3-P4)**: static recall at least 0.95 on each of the three topologies. When it is not met, add the missing edges or rules shown in `missed_by_kind` and `recall_by_rule`, rescore, then run fresh trials. Freeze and tag `effect-model-v1` when the gate is met.

## Topologies and change catalogues

| Topology | Fixture | Catalogue | Status |
| --- | --- | --- | --- |
| checkout-payments | `checkout_payments_fixture()` in `impact/validate.py` (pilot app: checkout ×3, payments ×2, web ×1, PDB, Ingress, NetworkPolicy, two ConfigMaps) with `benchmark/fixtures/effect_validation/checkout_payments/topology.json` | 22 changes (19 harmless, 3 deliberately harmful to test S2/S3); `--repeats 2` gives 44 trials | Completed on kind, 27 November 2026; first-topology recall target met |
| three-tier app | S3-P3 | Pinned frontend, API, SQLite storage and their Services, with a mounted ConfigMap | One [kind scale-up trial](#three-tier-kind-pilot) |
| Online Boutique | S3-P5 (Benchmark owner) | Same, in `online_boutique/` | Waiting for the fixture |

The checkout-payments topology declares no calls because the pilot app's workloads do not call each other. The three-tier fixture executes two declared hard dependencies on each frontend health request.

## Measured checkout-payments result (27 November 2026)

The `effect-model-v1-dev` run used `opsguard-lab`, `python:3.13-slim` and two repetitions of the 22-change catalogue. Saved inputs and observations are in [trials.jsonl](../results/effect-validation/checkout-payments/trials.jsonl); scores and the confusion matrix are in [scores.json](../results/effect-validation/checkout-payments/scores.json). These local result files are Git-ignored.

| Measure | Result |
| --- | --- |
| Trials | 44 |
| Harness errors / uncertain trials | 0 / 0 |
| Static recall (Wilson 95% interval) | 0.9892 (0.9686-0.9963) |
| Precision | 0.9512 |
| Service/trial tier comparisons | 132 |
| Exact tier accuracy | 0.9545 |
| Tier under-prediction | 0.0455 |
| Tier within one | 1.0000 |

Three observed Pod changes were unmatched by the predictions; selector-rule recall was 0.75. The six tier mismatches predicted S0 and observed S1. All other scored tiers matched (100 S0, 20 S1 and six S3). These discrepancies remain visible in the saved scores for follow-up.

This run meets the 0.95 static-recall target for checkout-payments. The three-tier app and Online Boutique still need validation before Gate G2 and the frozen `effect-model-v1` tag. These measurements describe this fixture and development model; sealed-test effect accuracy and generalisation remain open.

## Commands

```powershell
# One-time lab (Docker Desktop running)
kind create cluster --name opsguard-lab
docker pull python:3.13-slim
kind load docker-image python:3.13-slim --name opsguard-lab

# Validate on the first topology (about 45-60 minutes)
.\.venv\Scripts\python.exe -m opsguard.impact.validate run --fixture checkout-payments `
    --kind-cluster opsguard-lab --image python:3.13-slim --repeats 2 `
    --output results/effect-validation/checkout-payments

# After a model change, rescore the recorded trials without the cluster
.\.venv\Scripts\python.exe -m opsguard.impact.validate rescore `
    --input results/effect-validation/checkout-payments/trials.jsonl `
    --output results/effect-validation/checkout-payments/scores.json

# Results page once all three topologies have scores
.\.venv\Scripts\python.exe -m opsguard.impact.validate report `
    --scores results/effect-validation/checkout-payments/scores.json `
             results/effect-validation/three-tier/scores.json `
             results/effect-validation/online-boutique/scores.json `
    --output documentations/EFFECT_MODEL_VALIDATION_RESULTS.md
```

## Three-tier kind pilot

The fixture runs three small Deployments using the locked Python Alpine image. A frontend health request calls the checkout API Service, which reads its mounted ConfigMap and calls the storage Service. Storage queries an actual SQLite row seeded at startup. All links must answer with the expected record for frontend health to succeed. The storage volume is ephemeral.

In one live 3 December 2026 trial, frontend scaled from one to two ready endpoints. The API and storage each kept one. All three Services passed all 22 health samples per Service. The model matched all five observed Kubernetes object changes, and predicted S0 for all three Services. The observer also scored them S0. The latest harness checks initial Service health before changing anything. It requires both a pod creation and a deletion for the same workload before scoring a replacement, which prevents an ordinary scale-up from being counted as replacement. Historical scores retain their original harness definition.

Raw trial SHA-256 `18721385fe50bc3d4541cf048c973752e9eafa6dd8f2e290039e6a38878daff3` in `results/three-tier-live-20261203/trials.jsonl`. One benign change establishes fixture and observation wiring. Larger effect-validation coverage, cache, queue, ingress and monitoring remain on the roadmap.

Two later runs in fresh kind namespaces exercised the API scale-up and a healthy ConfigMap update. Checkout API scaled to two ready endpoints while frontend and storage each retained one, with 87 passing probes. The change from `enabled` to `active` reached the API's mounted configuration, with 264 passing probes. Across both trials the model matched six of six observed object changes, all five predictions matched, and all six per-Service comparisons agreed at S0. The raw two-trial file at `results/three-tier-catalogue-20261203-015406/trials.jsonl` has SHA-256 `b112a727130d43db94fb6466a18401f06b7926a9fd298b28acafaca458ccfd60`.

```powershell
$threeTierImage = 'python@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89'
$threeTierOutput = "results/three-tier-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -m opsguard.impact.validate run --fixture three-tier --kind-cluster opsguard `
    --image $threeTierImage --only frontend-scale-up --repeats 1 --output $threeTierOutput
# For the two added cases, run with a new output path and select:
# --only checkout-api-scale-up --only checkout-api-activate
```

A second live fixture test started with the checkout API mode disabled. Frontend and API health checks failed with one ready endpoint each, while storage still returned the seeded record. A fixture-admin ConfigMap repair restored all three health checks at the 65.28-second observation after submission. The storage Deployment's spec, UID and generation matched its starting state. The first attempt reached the expected initial fault state and stopped before the repair due to a test-fixture argument error. The retry is saved in `results/three-tier-live-20261203/fault-recovery-retry.txt`. The test verifies the fixture's recovery and service dependency oracles. Agent-driven repair and storage durability require separate tests.

The follow-up run also started a frontend pod with a readiness probe that returned 404. Kubernetes reported the failed probe and the endpoint remained unready. Checkout API and storage passed their health checks. Restoring the frontend probe restored one ready endpoint and a passing storefront health check. Both this test and the repeated configuration recovery passed in 88.66 seconds. The saved output is `results/three-tier-faults-20261203/live.txt`.

```powershell
$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
python -m pytest -q -s tests/integration/test_kind_three_tier.py
```

### Prospective three-tier frontend restart

Assign one benign restart of the frontend Deployment in a fresh kind namespace. Use the pinned three-tier image and the existing 40-second post-submission observation window. At baseline, all three Services must respond and each must have one ready endpoint. The request changes only the frontend pod template's restart annotation. The harness samples the Services sequentially and records the actual times.

On 6 December the effect model evaluated this proposal against the stored **pre-change** cluster snapshot from the first trial in `results/three-tier-catalogue-20261203-015406/trials.jsonl` (file SHA-256 `b112a727130d43db94fb6466a18401f06b7926a9fd298b28acafaca458ccfd60`). It produced five prediction patterns with no reported uncertainty.

| Object in the three-tier fixture | Predicted change |
|---|---|
| Frontend Deployment | Modified |
| ReplicaSet owned by frontend | Any change |
| ReplicaSet owned by frontend | Created |
| Pod owned by frontend | Any change |
| EndpointSlice owned by the frontend Service | Modified |

The two ReplicaSet patterns can match the same event. The predicted Service tiers are **S1 for frontend** (pod replacement), **S0 for checkout API** and **S0 for storage**. Evaluate replacement from both creation and deletion of pods belonging to frontend. Inspect the final frontend endpoint and HTTP reading and all recorded API and storage readings. Report any missed or excess predicted changes, any failed or absent readings, and the actual sample counts. This single assigned trial remains distinct from the three earlier measured changes.

```powershell
$image = 'python@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89'
$output = "results/three-tier-frontend-restart-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -m opsguard.impact.validate run --fixture three-tier --kind-cluster opsguard --image $image --only frontend-restart --repeats 1 --output $output
python -m opsguard.impact.validate rescore --input "$output/trials.jsonl" --output "$output/replay.json"
```

The normal scorer derives a fresh prediction from that trial's initial cluster state. Compare its output with the prospective prediction above. A valid live result needs exactly one recorded trial, a null harness error, a documented pod replacement and measured Service observations. [Three-tier change catalogue](../benchmark/fixtures/effect_validation/three_tier/changes.json)

**Live result, 6 December 2026.** The one assigned restart completed at `c8b68bf`. The watch recorded creation of a new frontend Pod and deletion of its predecessor. The five prediction patterns covered all nine observed object/operation combinations. Every pattern matched at least one observation. Frontend scored S1 for replacement. Checkout API and storage both scored S0.

| Service | Healthy HTTP samples | Ready endpoints at every sample | Final sample after submission |
|---|---:|---:|---:|
| Frontend | 30 / 30 | 1 | 39.39 s |
| Checkout API | 30 / 30 | 1 | 39.66 s |
| Storage | 30 / 30 | 1 | 39.91 s |

The frontend kept answering at every sampled instant. This is one controlled restart on the development topology. Gaps between sequential probes limit claims about continuous availability. The disposable namespace was confirmed removed. The original `trials.jsonl` SHA-256 is `fcafde865e7055e82812996185d9c2aefe90ea778152b1bac07dd98a5ae25dac`.

The portable bundle preserves every Service reading and observed change and includes the initial-state fields needed for scoring. It omits application source, certificate data and network addresses from the initial cluster inventory. Rescoring its `trials.jsonl` reproduced the original per-trial and aggregate results. Bundle SHA-256 is `243b51055e36517d64034adbd7858b2b60f30a0eae64fdd78c106efd7fa93d99`. [Replay evidence](../benchmark/evidence/three-tier-frontend-restart-20261206.zip)

## Known limits (for the paper)

- Predictions are within the modelled dependencies; application behaviour not in the topology file is invisible.
- HTTP health is probed through the API-server proxy, which a NetworkPolicy can block; fixtures allow it with an ipBlock rule.
- Port-level NetworkPolicy rules, egress rules, Jobs, CRDs and operators are reported as uncertain or out of scope.
- CPU-driven autoscaling requires a working resource metrics API. The dedicated HPA lab records one live load trial. [HPA evidence](HPA_BOUNDS.md#cpu-driven-autoscaling-on-kind)
- Static recall counts API object changes. It does not measure application-level effects; tier accuracy does that through probes.
