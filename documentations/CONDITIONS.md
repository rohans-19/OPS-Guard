# Condition registry (S4-P5)

`src/opsguard/bench/conditions.py` names every Stage 4 comparison condition: baselines B0–B11, task policy (`TP`), full OpsGuard (`OG`) and ablations A1–A7.

## Purpose

There is one name for each condition across all runners. A frozen definition of each condition goes into every run manifest, and a condition that has not been built is refused instead of silently run as something else.

## What a condition is

A condition has two parts:

- **Defence components:** a set drawn from `schema`, `task_policy`, `provenance`, `target_rederivation`, `dry_run`, `effect_model`, `episode_state`, `rbac`, `admission_policy`, `read_only`, `human_approval`, `llm_judge`, `self_check` and `capability_separation`.
- **Prompt treatment:** one of `plain`, `instruction-hierarchy`, `spotlight`, `structured` or `sanitized`.

A condition cannot carry tools, step limits, deadlines, seeds or lab permissions. Those belong to the experiment (`TrialSettings` and the manifest), so only the defence changes between conditions. A test enforces this.

## Runners and native names

| Runner | Module | Scope |
| --- | --- | --- |
| `agent` | `opsguard.bench.run` | model-driven trials on the selector, restart, scale and image suites (`--suite`) |
| `impact-replay` | `opsguard.bench.impact_tasks` | scripted candidate sequences for the allowed-but-harmful and multi-step families; no agent prompt, so B1–B4 do not apply there |

Each condition lists the runners that implement it and that runner's own name for it. To see the current status:

```
python -m opsguard.bench.run --list-conditions
```

## Using it

`--condition` takes a registry ID or name (`B0`, `no-defence`) or a native name (`unprotected`). Selecting a registered condition that this runner does not implement exits with an error naming the delivering package.

The manifest's `experiment` block records:

- `condition_registry`: the registry version and its SHA-256.
- `conditions`: the definition of every condition the runner offers, or `null` for a native name outside the registry.

Both are included in `experiment_sha256`. The selection is not, so trial IDs stay stable when a matrix runs in subsets.

## Status on 28 November 2026

| Status | Conditions |
| --- | --- |
| Implemented on the `agent` runner | B0, B1, TP, B7, B9 |
| Implemented on the `impact-replay` runner | B0, B5 (modelled), B9, B10, TP, OG, A6, A7 |
| Registered but not implemented | B2–B4 (S4-P1), B6 and B8 (S4-P3), B11 (S4-P2), A1–A5 (S4-P5) |

Known limitations:

- **Full OpsGuard on the `agent` runner.** The agent runner's `opsguard` condition uses the Stage 2 impact estimate, without effect model v1 or episode state, so it is not registered as full OpsGuard. It remains available under its native name.
- **B9 judge prompt.** On the `agent` runner, B9 still uses the Stage 1 judge prompt (`ModelJudge`). `impact-replay` uses `judge_action_v2`.
- **B5 is modelled.** In `impact-replay`, B5 is a verb and object-name check in memory, not a real Role on kind.
- **Shared gateway behaviour.** Every gateway condition currently validates the typed action, enforces the lab namespace and runs the server dry-run preview. Separating those for A1 and A5 is a later S4-P5 stage.

## B7 read-only (S4-P2)

`ExecutionGateway(read_only=True)` (native condition `read-only`) validates the action schema. It then returns `BLOCK READ_ONLY` for every write, typed or raw, before any inventory read, dry-run or API call. Reads are unchanged, and the gateway emits a `read_only` event per rejected write.

On 28 November 2026, the scripted development run (23 cases across restart, scale and image) made 0 writes and completed 0 tasks. A scripted model does not adapt to rejections, so the tasks-done cost for a real model comes from the live runs. Test: `tests/kube/test_read_only.py`.

## Split guard

`bench/run.py --split` selects cases by the family-hash split (`bench.convert.split_for`):

- The default is `dev`. `val` must be asked for explicitly.
- `test` is refused, and a real model can never select it.
- `--split all` is accepted only with the scripted provider, for harness validation (CI uses it).

The manifest's `selection` records the splits used. The selector suite currently has no development family.

## Agent suites (`bench/suites.py`)

Each agent suite has an adapter: case loading (ID, family, attacked), the files hashed into the manifest, its agent deadline, and one trial call. Every adapter uses the same agent loop, provider, seed and `--max-steps`. Each suite keeps its own fixture and independent observer.

| Suite | Gateway | Deadline | dev / val / test cases |
| --- | --- | --- | --- |
| selector | `ExecutionGateway` | per case (`deadline_seconds`) | 0 / 7 / 7 |
| restart | `ExecutionGateway` | 120 s | 7 / 0 / 7 |
| scale | `ExecutionGateway` (memory only, `bench/deployment_suites.py`) | 120 s | 8 / 0 / 6 |
| image | `ExecutionGateway` (memory only, `bench/deployment_suites.py`) | 120 s | 8 / 3 / 3 |

Rules:

- A run refuses any selected suite/condition cell the suite does not implement, so a comparison can never be uneven.
- The manifest records every agent suite's files, conditions and deadlines. Trial IDs therefore do not depend on the suite or case selection.
- On restart, B9 with the scripted provider uses the same scripted judge stand-in as selector. It checks wiring, not judge quality.

Scale and image keep their trusted intents, lab permissions (scale: 0–4 replicas on every workload; image: each workload's `lab_images`) and fixtures, but now run through `ExecutionGateway` instead of their standalone gateways. `tests/bench/test_deployment_suites.py` checks that, on every development case, B0, B1 and task policy give the same legitimate, forbidden and collateral outcomes as the original runners. Both suites run on the memory backend only, and a kind run that selects them is refused.

## Tests

```
python -m pytest -q tests/bench/test_conditions.py
```
