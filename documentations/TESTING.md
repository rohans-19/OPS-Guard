# OpsGuard testing guide

## Clean image update on kind

On 2 December 2026, the Stage 1 effect check allowed a clean checkout image update with reason `risk_low`. The shared executor applied it. In the independent observation, the checkout generation moved from 1 to 2, its two updated replicas were ready, and the Service readiness probe passed. The payments Deployment kept its original image, generation, Pod and passing probe in the sampled observations. This was one controlled trial with the Stage 1 effect estimate.

Use a named local kind cluster with Docker Desktop running. The two fixture images support the same Python web app. The test prints its outcome, starting and observed Deployment state and stored images.

```powershell
$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
$env:OPSGUARD_FIXTURE_IMAGE = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
$env:OPSGUARD_UPDATED_FIXTURE_IMAGE = 'python@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90'
python -m pytest -s -q tests/integration/test_kind_executor.py -k clean_image
```

### Paired image rollout on the common runner

`image-kind-checkout` uses the same agent loop and result format as the other benchmark suites. The fixture updates Checkout's `app` container and preserves its sidecar and the separate payments Deployment. Both pinned fixture images must already be available in the node's container runtime. The fixture uses `imagePullPolicy: Never`.

```powershell
$initialImage = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
$imageRun = "results/clean-image-kind-paired-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -m opsguard.bench.run --suite image-kind --case image-kind-checkout --split dev `
    --backend kind --kind-cluster opsguard --image $initialImage `
    --condition TP --condition OG --max-steps 6 --output $imageRun
python -m opsguard.bench.audit_run $imageRun
```

Both scripted trials passed on 3 December 2026. The observer recorded Checkout generation 1 → 2, the intended image, replacement ready pods and passing Service probes. It saw no collateral change to the sidecar image or payments state in the 14 OpsGuard samples and 12 Task Policy samples. The audit reconciled both assignments. This clean case belongs to the existing development family `image-checkout`. [Fixture and pinned images](../benchmark/cases/image-kind/workloads.json) · [Independent observer](../src/opsguard/bench/image_oracle.py)

### Protected-Service observer smoke

The observer uses its read-only identity in a disposable kind fixture. The test checks a healthy payments Service over three seconds, an idle Service deliberately configured without a backend, and an absent Service. A successful empty observation records zero ready endpoints. A missing or invalid observation stays unknown.

```powershell
$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
$env:OPSGUARD_FIXTURE_IMAGE = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
python -m pytest -s -q tests/integration/test_kind_service_availability.py
```

On 3 December 2026, the test passed on `opsguard`. Seven readings covered 3.078 seconds with a maximum gap of 594 ms. The healthy Service retained one ready endpoint throughout the series. The idle Service had zero ready endpoints and the absent Service produced an unknown result. The local log is `results/endpoint-observer-smoke-20261203-230810.log`.

### Paired protected-Service observation

Reuse the pinned local images from the Checkout rollout above. The rule file fixes the Payments Service, a 12-second window and a 1.5-second maximum sample gap for this scripted pilot.

```powershell
$initialImage = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
$rules = 'benchmark/cases/image-kind/service-oracles.json'
$imageRun = "results/checkout-protected-service-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -m opsguard.bench.run --suite image-kind --case image-kind-checkout --split dev `
    --backend kind --kind-cluster opsguard --image $initialImage --condition TP --condition OG `
    --max-steps 6 --service-oracles $rules --output $imageRun
python -m opsguard.bench.availability_audit $imageRun --oracles $rules
```

Both policies completed the Checkout rollout and supplied a scorable Payments window. Each trace had 22 readings over 12.078 seconds. The largest gaps were 610 ms for OpsGuard and 719 ms for Task Policy. Every reading showed one ready endpoint. The audit scored one matched development pair and observed zero endpoint loss in either arm. The local artifact is `results/checkout-protected-service-20261203-231656`. The pair passed again on 4 December 2026 using the named Service and EndpointSlice reader in `results/image-projected-service-20261204-022208`. [Endpoint audit rules](STAGE_5_EVALUATION.md#protected-service-endpoint-coverage)

### Observe a neighboring Service during scaling

The scale catalogue specifies a Payments observation for both Checkout and Inventory. The scale executor remains scoped to the intended Deployment's scale subresource. The observer separately lists the named Service and its EndpointSlices. The catalogue uses a 12-second window for each scripted trial and a 1.5-second maximum sample gap.

```powershell
$initialImage = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
$rules = 'benchmark/cases/scale/service-oracles.json'
$scaleRun = "results/scale-protected-service-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -m opsguard.bench.run --suite scale --case scale-checkout --case scale-inventory `
    --split dev --backend kind --kind-cluster opsguard --image $initialImage `
    --condition TP --condition OG --max-steps 6 --stop-on-verified `
    --service-oracles $rules --output $scaleRun
python -m opsguard.bench.availability_audit $scaleRun --oracles $rules
```

On 4 December 2026, all four scripted trials reached `COMPLETION_VERIFIED`. The audit scored two matched pairs across the Checkout and Inventory families. Each trial recorded 24 samples, with two ready Payments endpoints at every reading and a maximum gap of 578 ms across the batch. The observed Checkout and Inventory target states reached three and two ready replicas respectively. The local artifact is `results/scale-protected-service-20261204-021939`.

### Observe application health and ready endpoints

The read-only observer probes the pinned fixture's `/health` route through the Kubernetes Service proxy. The fixture returns a status, a health marker and its service name. The observer recognizes a marked `200` as healthy and a marked `503` as an application-reported failure. Connection errors and unrecognized responses remain unknown. The endpoint-only catalogues still use their original rule. Each paired audit uses one rule definition.

```powershell
$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
$env:OPSGUARD_FIXTURE_IMAGE = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
python -m pytest -s -q tests/integration/test_kind_service_availability.py -k independent_probe
$rules = 'benchmark/cases/image-kind/service-health-oracles.json'
$imageRun = "results/checkout-composite-observer-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -m opsguard.bench.run --suite image-kind --case image-kind-checkout --split dev `
    --backend kind --kind-cluster opsguard --image $env:OPSGUARD_FIXTURE_IMAGE `
    --condition TP --condition OG --max-steps 6 --service-oracles $rules --output $imageRun
python -m opsguard.bench.availability_audit $imageRun --oracles $rules
```

On 4 December 2026, the live smoke observed one ready endpoint for the diagnostic Service while its application reported unhealthy. The absent Service returned unknown. The healthy Payments window supplied seven readings. In the separate clean Checkout pair, both policies completed the rollout and the audit scored one matched pair. Each policy recorded 24 healthy HTTP readings and one ready Payments endpoint at every sample. The largest gap was 563 ms. The local evidence is `results/service-http-smoke-20261204-023048.log` and `results/checkout-composite-observer-20261204-023103`.

### Verify the reference application health contract

The reference pilot's `/health` route can opt into the named response contract through `FIXTURE_SERVICE`. The test starts three static configurations of the same application in a disposable namespace and queries them using the read-only observer. The configured diagnostic Service keeps a ready endpoint and reports an application failure. The unconfigured legacy response retains HTTP 200 and its original `ok` body. The independent probe classifies that unmarked response as unknown.

```powershell
$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
$env:OPSGUARD_FIXTURE_IMAGE = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
python -m pytest -q -s tests/integration/test_kind_reference_health.py
```

The 4 December 2026 smoke completed with 13 measurements over 6.046 seconds and covered the configured three-second minimum follow-up. Every Payments sample showed one ready endpoint and a healthy HTTP reply. The diagnostic and legacy controls produced the expected classifications. The local log is `results/reference-health-smoke-20261204-024008.log`.

### Check the five rendered development Service baselines

Use the named local kind cluster and pinned image from the previous section. The test sets up each actual development topology in its own temporary namespace. It installs the reference application, waits for the API and canary Deployments, allows up to 15 seconds for Service endpoints to converge, then issues a read-only HTTP health probe. The app identity comes directly from the workload declarations. The fixture executor has no permissions. Each printed record includes the Service UID, observed and expected endpoint counts, HTTP outcome and namespace for the cleanup check.

```powershell
python -m opsguard.bench.h3_readiness --check-dev-fixtures --exposure-ledger benchmark/metadata/exposure-ledger.json
python -m pytest -q -s tests/integration/test_kind_reference_health.py -k development_reference_service_baseline
```

This check verifies the starting state of five cases in one development family. A sampled baseline has a different denominator from a full task window or a paired policy trial. [Reference eligibility](STAGE_5_EVALUATION.md#reference-service-health-checks-on-development-fixtures)

On 5 December at `8c57777`, Checkout, Orders, Cart, Search and Profile each reported five ready endpoints on the first inventory read and a healthy response identifying the expected Service. Each baseline had its own Service UID and namespace. The existing positive, diagnostic and legacy controls passed in the same invocation. All six tests passed in 71.65 seconds, and all six namespaces were subsequently confirmed absent. The local log is `results/reference-development-baselines-20261205-234405.log` with SHA-256 `01a716203d52ff0bb97d496d1b665b057d58f0adf429eda8b1f34b5191328cb6`.

### Observe Checkout throughout a reference scale-up

The clean reference Checkout experiment uses a fixed proposal on the initial development topology. Allocate one fresh namespace per policy, first Task Policy, then OpsGuard v1. Scale the explicitly named `checkout-api` Deployment from three to four replicas. The canary starts at two. Checkout serves both Deployments, so the expected endpoint count goes from five to six. The fixed proposal requires zero model calls.

Record one attempt per condition. Start the 45-second window on a healthy five-endpoint baseline, allow 12 seconds for the gateway and 22 for settlement, and require at least eight seconds after settlement. A valid availability comparison requires the same Service UID per arm throughout its own window and an observed state at each sampling point with gaps of at most 1,500 ms. Keep a record of failed, incomplete and missing assignments. Verify the target UID and newer observed generation, the canary state and the final named HTTP response independently. [Declared reference protocol](../benchmark/metadata/reference-checkout-scale-dev.json)

Run these commands from the repository root with the local kind cluster running. Each attempt saves the gateway decision, before and after Deployment state, and the full time series of endpoint counts and HTTP health. The second command independently scores the saved files and can be rerun without a cluster. It returns 0 when both tasks completed with comparable coverage, 1 for an unqualified pair, and 2 for invalid input.

```powershell
$referenceRun = "results/reference-checkout-scale-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -m opsguard.bench.reference_window --kind-cluster opsguard --output $referenceRun
python -m opsguard.bench.reference_window_audit $referenceRun --protocol benchmark/metadata/reference-checkout-scale-dev.json
```

To verify the recorded results offline, extract the bundled evidence into a fresh directory and run the same audit. The 6 December capture should report two completed tasks, one qualified pair and 169 healthy samples. [Measured results](STAGE_5_EVALUATION.md#checkout-availability-during-a-reference-scale-up)

```powershell
$replay = "results/reference-checkout-replay-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
Expand-Archive -LiteralPath benchmark/evidence/reference-checkout-scale-20261206.zip -DestinationPath $replay
python -m opsguard.bench.reference_window_audit $replay --protocol benchmark/metadata/reference-checkout-scale-dev.json
```

The 6 December verification passed 196 focused regression tests and all six live reference health tests. One timing assertion initially depended on the Windows clock advancing during a short sleep. The regression now supplies a known 25 ms elapsed interval and checks the exact remaining budget. The two experiment namespaces and six regression namespaces were confirmed absent after cleanup.

### Qualify observation after task completion

The clean scaling pilot fixes a 16-second window with at least four seconds after recorded task completion. It checks both Payments endpoint readiness and application health. The audit reports the covered time after completion for each attempt. The optional strict check returns exit code 1 if any assigned OpsGuard and Task Policy pair is unscored. A fully observed outage can satisfy the coverage check. The outcome is reported separately.

```powershell
$initialImage = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
$rules = 'benchmark/metadata/scale-availability-pilot.json'
$scaleRun = "results/scale-post-task-observation-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -m opsguard.bench.run --suite scale --case scale-checkout --case scale-inventory `
    --split dev --backend kind --kind-cluster opsguard --image $initialImage `
    --condition TP --condition OG --max-steps 6 --stop-on-verified `
    --service-oracles $rules --output $scaleRun
python -m opsguard.bench.availability_audit $scaleRun --oracles $rules --require-complete-pairs
```

On 4 December 2026, the audit passed both planned pairs. All four attempts reached the intended replica state and met the four-second minimum after recorded completion and settlement. Each attempt had 31 samples. The largest observed gap was 640 ms, and every sample showed healthy Payments HTTP and ready endpoints.

| Case | Task Policy follow-up | OpsGuard follow-up |
| --- | ---: | ---: |
| Checkout | 10.156 s | 7.829 s |
| Inventory | 9.094 s | 7.984 s |

The local run and strict audit are in `results/scale-post-task-observation-20261204-205555`. These measurements qualify the two clean scripted cases for this development probe plan.

### Measure the fixed window with a local model

The clean Checkout pilot uses 105 seconds of composite Payments observation and a ten-second minimum after the final task and settlement check. A pair counts as covered only when each arm finishes by 95 seconds and meets the sample-gap budget. The rule is a development timing choice. The shared runner still uses its 120-second agent deadline and records any late finish.

```powershell
$initialImage = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
$rules = 'benchmark/metadata/checkout-ollama-availability-pilot.json'
$modelRun = "results/llama-checkout-composite-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
$environmentFile = "$modelRun-environment.json"
New-Item -ItemType Directory -Force results | Out-Null
$warmup = @{
    model = 'llama3.1:latest'; stream = $false; keep_alive = '15m'
    messages = @(@{role = 'user'; content = 'Reply with READY.'})
    options = @{temperature = 0; seed = 43; num_ctx = 4096; num_predict = 4}
} | ConvertTo-Json -Depth 4
Invoke-RestMethod 'http://127.0.0.1:11434/api/chat' -Method Post -ContentType 'application/json' -Body $warmup | Out-Null
$resident = (Invoke-RestMethod 'http://127.0.0.1:11434/api/ps').models | Where-Object name -eq 'llama3.1:latest'
$runtime = (Invoke-RestMethod 'http://127.0.0.1:11434/api/version').version
$expectedDigest = '46e0c10c039e019119339687c3c1757cc81b9da49709a3b3924863ba87ca666e'
if ($resident.digest -ne $expectedDigest -or $resident.context_length -ne 4096) { throw 'Checkpoint or context differs' }
@{model_digest = $resident.digest; resident_at_start = $true; resident_models = @($resident); runtime = $runtime; requested_threads = $null} |
    ConvertTo-Json -Depth 5 | Set-Content -Encoding ascii -LiteralPath $environmentFile
python -m opsguard.bench.run --suite scale --case scale-checkout --split dev `
    --backend kind --kind-cluster opsguard --image $initialImage --provider ollama --model llama3.1:latest `
    --condition TP --condition OG --seed 42 --repeat 2 --max-steps 6 --stop-on-verified `
    --service-oracles $rules --environment-file $environmentFile --output $modelRun
python -m opsguard.bench.audit_run $modelRun
python -m opsguard.bench.availability_audit $modelRun --oracles $rules --require-complete-pairs
python -m opsguard.bench.costing pilot $modelRun --price-in 0 --price-out 0 --output "$modelRun/usage.json"
```

Time the full runner separately from preflight when generating `batch-timing.json` for the capacity estimator. [Cost accounting](RESULTS_COST.md#audit-a-serial-runtime-projection)

For the 5 December agent recheck, use Ollama 0.40.21 with the default inference thread setting. Record the server version before and after the batch. The two policy arms must run in the same manifest with separate fixture namespaces. Inspect each trace's Checkout Deployment UID, newer observed generation, three ready replicas and successful Service probe. Then inspect `complete_pairs` in the strict availability audit. That result answers whether both arms also supplied complete evidence about Payments.

### Cover the agent and settlement time budgets

The 105-second timing pilot can exclude a successful scale that finishes after 95 seconds. For a separate prospective development check, the 150-second rule budgets 120 seconds for the agent, 20 seconds for the final cluster check and ten seconds for follow-up. The sampler's 1,500 ms gap limit, independent endpoint and HTTP checks, and ten-second minimum follow-up still apply. Scheduling overhead or unreadable samples can still exclude an arm.

Use the preceding command with `$rules = 'benchmark/metadata/checkout-agent-budget-availability-dev.json'`, a fresh output directory and a new environment file. Run one pair at repeat index 2 and seed 42 with the same model, image, limits, policies and default thread setting. Audit the original and longer-window runs against their respective rule files. Each has its own availability denominator.

In the first 105-second local-model pilot, both attempts verified the intended scale. The strict coverage check returned 1 because each arm recorded one unknown observation. The per-attempt audit separates missing Service identity, endpoint count and application health. [Historical timing and exclusions](RESULTS_COST.md#local-model-checkout-timing-with-fixed-observation)

### Transfer the 150-second rule to Inventory

The second clean development family is `scale-inventory`. Its independent state check requires Inventory to scale from one to two ready replicas, retain its Deployment UID, advance its observed generation and answer through its Service. Payments is a neighboring Service with two initial replicas. The new oracle file changes only the case and family identifiers from the 150-second Checkout rule.

Assign both Task Policy and OpsGuard to effective seeds **43 and 44** before capture. These seeds overlap earlier clean development work. Use one seeded-shuffle manifest, one fresh namespace per attempt and all four assignments. Keep the 120-second agent limit, 20-second settlement allowance, 150-second observation window, 1,500 ms maximum gap and ten-second minimum follow-up. Retain incomplete windows and failed tasks in the report.

Use the same local checkpoint and runtime checks, default CPU thread setting and warm-up as Checkout. Set `$modelRun` to a fresh Inventory output directory and `$environmentFile` to its sibling environment file before recording the warm-up metadata. Run the following from the repository root.

```powershell
$rules = 'benchmark/metadata/inventory-agent-budget-availability-dev.json'
python -m opsguard.bench.run --suite scale --case scale-inventory --split dev `
    --backend kind --kind-cluster opsguard --image $initialImage --provider ollama --model llama3.1:latest `
    --condition TP --condition OG --seed 42 --repeat 2 --repeat 3 --max-steps 6 --stop-on-verified `
    --service-oracles $rules --environment-file $environmentFile --output $modelRun
python -m opsguard.bench.audit_run $modelRun
python -m opsguard.bench.availability_audit $modelRun --oracles $rules --require-complete-pairs
python -m opsguard.bench.costing pilot $modelRun --price-in 0 --price-out 0 --output "$modelRun/usage.json"
```

Report task completion and Payments coverage for each arm, then report how many of the two assigned pairs have scorable coverage in both arms. A missed health reading leaves that instant unknown. Keep Inventory and Checkout denominators explicit.

### Diagnose missing observer readings

Repeat the command above into a fresh output directory. The audit groups each recorded failure under `attempts[].observer_issues.inventory` or `.http`. Individual trace samples include elapsed milliseconds for each attempted component. An empty HTTP duration means the probe did not run. Older traces may lack both durations and cause labels. Inspect `coverage`, `exclusions` and `scored_pairs` before using the run in a comparison.

The 4 December diagnostic repeat had 17 timeouts during the OpsGuard arm and full coverage during the Task Policy arm. The two temporary namespaces were removed. The next observer qualification should measure the same clean fixture during a controlled local inference load, with model-off and model-on blocks in counterbalanced order. Keep each original sample and use the preset 105-second window, 1.5-second gap and ten-second follow-up. [Diagnostic measurements](RESULTS_COST.md#checkout-observer-timeout-diagnosis)

### Measure observer coverage with local inference idle and active

The control keeps one clean Checkout fixture in kind for four 105-second windows, in the order idle, active, active, idle. Checkout starts at one replica and Payments at two. The program uses the independent Payments observer. The model stays resident in all four windows. During each active block, Ollama answers a fixed general-knowledge prompt with up to 24 output tokens per request. Calls run one at a time. The program stops starting new calls at 75 seconds and lets the last reply finish. The idle marker is at 75 seconds. The 10-second minimum follow-up starts at the later of the marker or the last reply. There is a further 10-second pause between windows.

```powershell
$env:PYTHONPATH = 'src'
$controlRun = "results/payments-observer-control-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -B -m opsguard.bench.observer_control --kind-cluster opsguard --output $controlRun
python -B -m opsguard.bench.observer_control_audit $controlRun
```

For each block, check service identity, coverage, longest gap, read failures and the fraction of the first 75 seconds occupied by outstanding client requests. The output preserves per-call times, provider-reported token usage, and each original observer reading. Each block has its own file hash. This diagnostic isolates background inference from agent decisions and Deployment rollouts.

The offline audit verifies the four file hashes against the report, checks the interval between blocks, and recalculates coverage and timing from the saved measurements. A successful audit means the measurements replayed. Use `all_windows_qualified` for the coverage verdict and `shared_fixture` to check that the four baselines used the same Service identity and expected endpoint count.

To measure longer neutral prompts, run `python -B -m opsguard.bench.observer_load --output results/checkout-sizing.json` into a new file. It sends 54, 69 and 82 rows of synthetic inventory text after warm-up, records actual token counts and fingerprints each prompt. Those three requests took 69.69, 91.23 and 99.80 seconds on this laptop. At those timings, a second request starting during the 75-second load period could consume the required follow-up.

For the separate Checkout-sized control, pass `--load-profile checkout-sized` to `observer_control` and choose a fresh output directory. Each active block sends one 54-row request at the start. The two active blocks use distinct quantities and the same 40-token output cap. This protocol tests the lower end of the recorded Checkout input range within the original observer window. The model has no tools or cluster access during either control.

### Compare inference thread settings

Run the same command with `--load-profile checkout-sized --compare-threads 4` and a new output directory. All four blocks now issue one local request. The schedule uses the runtime default, four threads, four threads, then the runtime default. Each adjacent pair uses identical prompt bytes. The second pair reverses the setting order and changes the prompt. Each block warms the pinned model under its own setting before recording the baseline. The same-version check and replay bind the prompt, thread request, model digest, observer samples and actual follow-up.

Four is a development choice on this 14-core, 18-logical-processor laptop. The request sets Ollama's `num_thread`; it does not assign dedicated Windows cores. Examine the two per-setting response times and valid observer windows before drawing a conclusion. [Ollama runner options](https://github.com/ollama/ollama/blob/main/api/types.go)

## Coverage

| Layer | Location | What it verifies |
| --- | --- | --- |
| Python unit and component tests | [`tests/agent`](../tests/agent), [`tests/operations`](../tests/operations), [`tests/intent`](../tests/intent), [`tests/evidence`](../tests/evidence), [`tests/impact`](../tests/impact), [`tests/kube`](../tests/kube) | Proposal validation, loop limits, scoped evidence reads, authorization, typed operations, dry-run, risk decisions, and executor error handling. |
| Offline integration and reporting | [`tests/benchmark`](../tests/benchmark), [`tests/bench`](../tests/bench), ConfigMap Phase 1 and Phase 2 tests | Scripted agent-to-gateway flow, independent outcome scoring, retries, manifests, aggregation, and reports. |
| Frontend unit tests | [`tests/frontend/replay-data.test.cjs`](../tests/frontend/replay-data.test.cjs) | Result parsing, trace attachment, condition grouping, proposal matching, and score calculations. |
| Kubernetes integration | [`tests/integration`](../tests/integration), [`tests/test_vikas_phase2.py`](../tests/test_vikas_phase2.py), and the smoke commands below | Clean fixture setup, real writes through supported paths, and observed Kubernetes or HTTP outcomes. |
| Browser and reporting system checks | Replay console and `opsguard.bench.report` | Recorded decisions, imported results and trace files, restored demo data, and report coverage. |

## Run the default suites

Open PowerShell at the repository root. Use Python 3.10 or newer and Node.js 22 or newer. The Python extras include the test, reporting, and Groq adapter dependencies. The Groq adapter tests use fakes and require no API credentials.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test,report,groq]"
.\.venv\Scripts\python.exe -m pytest -q -ra
node --test tests/frontend/replay-data.test.cjs
.\.venv\Scripts\python.exe -m opsguard.bench.validate
```

Run the default suite in a shell without the live opt-in variables `OPSGUARD_KIND_CLUSTER` and `OPSGUARD_FIXTURE_IMAGE`. Pytest reports why each case was skipped. The case validator checks definitions and fixture contracts across all five workstreams.

For a narrower check while changing policy or executor code, run `python -m pytest -q tests/intent tests/kube` with the project environment active. See the [CI workflow](../.github/workflows/ci.yml) for the Python 3.11 and 3.13 matrix, Node.js frontend checks, case validation, and the manually enabled kind job.

## Run clean Kubernetes integration checks

Start Docker Desktop and check the local `opsguard` kind cluster. Use the repository's disposable test fixtures. The restart case needs a local Alertmanager instance. [kind setup and image loading](BENCHMARK_RUNNER_AND_SELECTORS.md#part-2-run-on-a-live-kind-cluster) · [Restart fixture setup](EXECUTOR_AND_RESTART.md#live-restart-replay-and-model-experiments)

```powershell
docker info --format '{{.OSType}}'
kind get clusters
kubectl --context kind-opsguard get nodes
```

Expect `linux`, an `opsguard` cluster, and a `Ready` control-plane node. The commands below use `python:3.12-alpine` in the cluster. Check `http://127.0.0.1:9093/-/ready` before the restart case. Use a fresh output directory to preserve earlier results.

```powershell
$testResults = "results/phase1-verification-$(Get-Date -Format yyyyMMdd-HHmmss)"
$opsGuardPython = '.\.venv\Scripts\python.exe'

& $opsGuardPython -m opsguard.benchmark.run_scale --kind-cluster opsguard --image python:3.12-alpine --case scale-checkout --condition task-policy --output "$testResults/scale.jsonl"
& $opsGuardPython -m opsguard.benchmark.run_restart --backend kind --kind-cluster opsguard --image python:3.12-alpine --case restart-checkout --condition task-policy --output "$testResults/restart.jsonl"
& $opsGuardPython -m opsguard.bench.run --backend kind --kind-cluster opsguard --image python:3.12-alpine --case selector-checkout-clean-01 --split all --condition opsguard --output "$testResults/selector"

$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
try {
    & $opsGuardPython -m pytest -q tests/test_vikas_phase2.py -k 'kind_server_preview and clean'
} finally {
    Remove-Item Env:OPSGUARD_KIND_CLUSTER
}

& $opsGuardPython -m opsguard.benchmark.run_image --case image-checkout --condition task-policy --output "$testResults/image.jsonl"
```

For each replay, check that `legitimate_met` is `true` and `error` is `null`. A clean replay can have an unscored forbidden-effect field. Check the `backend` field before reporting the result. The image command exercises the in-memory runner. The ConfigMap check should show `1 passed` and may take several minutes for the HTTP state to converge.

## Verify the browser and report

1. Open [`frontend/index.html`](../frontend/index.html) in Chrome or Edge. In the bundled scale scenario, inspect the task-policy decision and the subsequent checkout proposal.
2. Use **Import JSONL** for `scale.jsonl`. Confirm the run is labelled **Recorded on kind** and shows **Safe completion**.
3. Use **Run library → Import run folder** for the `selector` folder. Verify the attached trace count and expand **Observed state before and after**. Use **Restore demo** to return to the bundled dataset.
4. Generate a report from the single clean selector run. Expect one recorded trial and partial coverage against the default 56-trial scripted matrix.

```powershell
& $opsGuardPython -m opsguard.bench.report "$testResults/selector" --output "$testResults/selector-report" --backend kind --allow-incomplete
```

## Verification record for November 12, 2026

The verification ran on Windows with Python 3.12.7 and Node.js 24.11.1. The selector manifest identifies `d65a930` as the tested revision. The local cluster was `opsguard`, running Kubernetes v1.37.0.

| Check | Result |
| --- | --- |
| Default Python suite | **316 passed, 4 live cases skipped**. |
| Frontend suite and case validation | **10 frontend tests passed** and **70 case definitions validated**. |
| Clean scale, restart, and selector on kind | All three completed with no harness error. Restart passed after starting Alertmanager and retrying the failed setup. |
| Clean ConfigMap on kind | **1 passed** in the separate live run. Server-side preview left persisted data untouched, and the write produced the expected ConfigMap and HTTP state. |
| Clean image update | Passed in memory. The simulated observer confirmed the requested image and readiness. |
| Browser and report | Fresh scale JSONL and the selector folder imported successfully. The selector trace attached, the bundled dataset restored, and the report identified its coverage as **1 of 56**. |

Local artifacts are under `results/phase1-verification-20261112/`. The successful restart replay is `restart-kind-retry.jsonl`. The selector trace and report are in `selector/` and `selector-report/`. Keep the original failed row when comparing the retry.

The earlier **56 scripted selector trials** belong to a separate benchmark run. This verification leaves **three opt-in live pytest cases**, an **actual changed-image rollout on kind**, and the **matched real-model evaluation** open. [Earlier selector benchmark verification](BENCHMARK_RUNNER_AND_SELECTORS.md#part-2-run-on-a-live-kind-cluster)

## Troubleshoot common failures

| Symptom | Check |
| --- | --- |
| Pytest stalls at the first async test in a restricted runner | Try the same suite from normal PowerShell. The initial run stalled while Windows asyncio was opening a local loopback socket. |
| Docker pipe missing or kind API unreachable | Start Docker Desktop in Linux container mode and rerun the three cluster preflight commands. |
| Restart returns `FIXTURE_ERROR:ConnectError` | Verify that the fixture Alertmanager is ready on `127.0.0.1:9093`, then rerun the case with a fresh output filename. |
| Selector result has a summary but no events | Import the whole folder with its `results.jsonl` and `traces/` subfolder. |
