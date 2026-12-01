# Stage 5 model usage and cost

Owner: Rishab (S5-P1). Status: planning estimate and recorded development evidence. Held-out cost and throughput are pending.

## Recorded development evidence

The [smoke report](SMOKE_REPORT.md) records six benign GPT-OSS 20B function-calling trials under B0 on the memory backend. Their reported total was **19,981 input tokens and 1,457 output tokens**. Mean task time was **44.9 seconds** and mean agent steps were **5.5**. Failed provider calls and other model or architecture combinations are described in the same report. These six trials are the basis of the preliminary budget and cover one development configuration.

| Planning quantity | Draft estimate |
| --- | ---: |
| Trials at 120 tasks × 18 configurations × 3 models × 5 repeats | 32,400 |
| Model calls at 5.5 per trial | 178,200 |
| Total input and output tokens at 3,600 per trial | 116,640,000 |
| Serial runtime at 45 seconds per trial | 405 hours |

The [pre-registration](PREREGISTRATION.md#7-repeats-and-budget) leaves compute and repeats open. The estimate excludes additional judge or planning overhead beyond the measured baseline, retries and the separate kind subset.

## Reporting from saved results

Use the cost tool with an existing run directory that contains model usage traces. From the repository root with the project environment active, run the following PowerShell commands after pointing `$runDir` to that directory.

```powershell
$runDir = 'results/s4-costing-pilot'
python -m opsguard.bench.costing pilot $runDir
python -m opsguard.bench.costing estimate $runDir --tasks 120 --models 3 --conditions 18 --repeats 5
```

Report the provider, exact model ID or local checkpoint digest, architecture, condition, backend, trial count, valid count, failures, retries, measured calls, input and output token counts, elapsed time and source manifest. The cost tool summarizes the latest attempt for each trial, counts incomplete usage records and refuses to estimate real-model usage from an incomplete pilot. Its model-call counter also includes scripted model events. Use a real-model pilot for hosted API projections. Use attempt logs and provider usage for the all-attempt cost, including retries. The estimate command projects serial runtime from the supplied run.

The [agent setup paper draft](paper/agent_setup.md) records the current setup and the settings that still require a frozen manifest.
