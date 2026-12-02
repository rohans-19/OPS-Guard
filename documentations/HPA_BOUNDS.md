# HPA bounds authorization

The operator confirms the namespaced autoscaler, the Deployment it controls and the exact minimum and maximum replica counts. The typed `set_hpa_bounds` proposal accepts two positive integers in order and the autoscaler’s name. The gateway verifies the signed intent and the live workload reference, checks the fixture bounds, previews a replica-bounds-only update and applies the configured CEL rules. The write carries the live object’s UID and resource version and requires the executor’s signed approval for that preview. An API-server admission policy checks the same bounds and preserves the target, metrics, behavior and ownership for the matched lab identity. [Kubernetes HPA API](https://kubernetes.io/docs/reference/kubernetes-api/autoscaling/horizontal-pod-autoscaler-v2/)

## Recorded kind result

The Windows lab used the `opsguard` kind cluster, a fresh fixture namespace and the Linux amd64 Python 3.12 Alpine manifest. A separate observer read the persisted objects. The focused run on 2 December 2026 completed 70 tests, including this live test, the HPA unit tests and the compiler suite.

| Check | Outcome |
|---|---|
| Initial state | Checkout autoscaler had bounds 1–3 and targeted Deployment `checkout`. |
| API admission preview requested 2–4 | HTTP 422 from the installed bounds rule. |
| Gateway proposal requested 2–4 | `BLOCK HPA_BOUNDS_NOT_AUTHORIZED`. The saved autoscaler spec was unchanged before any accepted action. |
| Gateway proposal requested 2–5 | `ALLOW WRITE_ACCEPTED`. The observer read bounds 2–5 and one newer generation on the same autoscaler UID. |
| Protected state | The autoscaler kept its target and metrics. The payments Deployment spec stayed the same. |

This run measures authorization and persistence of the bounds. Additional evidence is due for metric-driven scaling, the shared benchmark case runner and the remaining evidence channel placements and tasks.

## Reproduce on Windows

Run from the repository root with Docker Desktop running, a named kind cluster, and the project's test dependencies installed. The fixture uses separate reader, executor and observer accounts and a fresh namespace. The printed test summary contains the decisions and observed specs.

```powershell
$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
$env:OPSGUARD_HPA_FIXTURE_IMAGE = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
python -m pytest -s -q tests/integration/test_kind_hpa_bounds.py tests/kube/test_hpa_bounds.py tests/policy
```

Use the matching platform digest from the [image lock](../benchmark/images.lock) if your kind node runs a different architecture.
