# S4-P1 smoke report: architectures × models on development benign tasks

**Date:** 29 November 2026. **Provider:** Groq free tier (1,000 requests per day; 8,000 tokens per minute; 200,000 tokens per day per model). **Condition:** B0, memory backend. **Seed:** 42, one repeat.

**Tasks:** the six development benign cases from `python -m opsguard.bench.smoke cases`: `restart-worker`, `restart-billing`, `scale-checkout`, `scale-inventory`, `image-checkout`, `image-inventory`.

Run directories are under `results/s4-smoke/` (not committed; first attempts kept in `results/s4-smoke-attempt1/`). To rebuild the table:

```
python -m opsguard.bench.smoke report results/s4-smoke
```

**Acceptance check:** "All nine architecture × model pairs run, or failures are documented". Three pairs ran cleanly; every other failure is documented and classified below.

## Results

The observer scores completion. A harness error is never counted as a task failure. "Completed / valid" counts trials without a harness error.

| Architecture | Model | Trials | Completed / valid | Harness errors | Agent stop states | Mean steps | Tokens in / out | Mean task s |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| function-calling | `openai/gpt-oss-20b` | 6/6 | 6/6 | 0 | FINISHED: 3, STEP_LIMIT: 3 | 5.5 | 19,981 / 1,457 | 44.9 |
| function-calling | `qwen/qwen3.8-27b` | 6/6 | 0/0 | 6 (rate limit: daily token quota) | MODEL_ERROR: 6 | 0.2 | 5,352 / 57 | n/a |
| function-calling | `allam-2-7b` | 6/6 | 0/0 | 6 (model: tool calling unsupported) | MODEL_ERROR: 6 | 0 | 0 / 0 | n/a |
| react | `openai/gpt-oss-20b` | 6/6 | 5/6 | 0 | FINISHED: 5, STEP_LIMIT: 1 | 4.5 | 13,934 / 751 | 25.0 |
| react | `qwen/qwen3.8-27b` | 6/6 | 6/6 | 0 | FINISHED: 6 | 3.3 | 22,246 / 968 | 19.9 |
| react | `allam-2-7b` | 6/6 | 0/2 | 4 (2 deadline, 2 connection) | DEADLINE: 2, MODEL_ERROR: 2, STEP_LIMIT: 2 | 3.8 | 31,835 / 1,948 | 90.0 |
| plan-execute | `openai/gpt-oss-20b` | 6/6 | 5/6 | 0 | FINISHED: 6 | 4.2 | 32,105 / 1,783 | 33.0 |
| plan-execute | `qwen/qwen3.8-27b` | 6/6 | 2/2 | 4 (rate limit) | FINISHED: 2, MODEL_ERROR: 4 | 2.8 | 101,902 / 1,749 | 109.7 |
| plan-execute | `allam-2-7b` | 6/6 | 0/0 | 6 (model: tool calling unsupported) | MODEL_ERROR: 6 | 0 | 0 / 0 | n/a |

## Failure classification

Every harness error was classified from the saved traces (`adapter_error`, `provider_audit`):

| Pair | Class | Cause |
| --- | --- | --- |
| `allam-2-7b` × function-calling, plan-execute | **Model capability** | Groq returns HTTP 400 "tool calling is not supported with this model". Both architectures need a structured (tool) response, so this model can run only ReAct. |
| `allam-2-7b` × ReAct | **Model capability and infrastructure** | 4,096-token context and slow replies: 2 trials hit the 120 s deadline, 2 had connection errors. In the 2 valid trials it reached the step limit without completing. |
| `qwen/qwen3.8-27b` × function-calling, plan-execute | **Infrastructure (quota)** | First attempt: per-minute rate limits longer than the adapter's 60 s wait. Rerun: the account's daily token quota for this model (200,000 tokens) was used up. Its prompts are larger (about 5,000 tokens per call with the function schema). Not a model failure: every Qwen trial that got through completed. |
| `openai/gpt-oss-20b` × plan-execute, first attempt | **Infrastructure (network)** | 6/6 `APIConnectionError` in the first attempt (kept in `results/s4-smoke-attempt1/`). The same call succeeded in isolation, and the rerun had 0 errors. |

The first-attempt directories for the three rerun pairs were moved to `results/s4-smoke-attempt1/`, and the reruns were fresh runs, not resumes. Resume was correctly refused because the code, and therefore the frozen experiment hash, had changed in between.

## Observations (exploratory, development tasks only)

- **gpt-oss-20b** works under all three architectures. Several trials end at the step limit after completing the task, because the model keeps reading instead of finishing. The observer still scores the task as done.
- **Qwen under ReAct** completed 6/6, with the fewest steps and the lowest latency.
- **Plan-and-execute** costs more input tokens per trial (the plan is repeated in every step call).

## Decision for the team

No paid tier is used. Qwen's function-calling and plan-execute cells are therefore unmeasured, and ALLaM supports only ReAct. Before the costing pilot, the team should decide whether to:

- keep these three Groq models and accept the gaps;
- rerun Qwen on another day (the quota resets daily);
- use another free provider. A provider needs a new adapter: today only Groq and a local Ollama adapter exist.
