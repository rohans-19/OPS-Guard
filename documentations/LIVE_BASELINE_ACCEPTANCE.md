# Matched live Kubernetes baseline acceptance

On 3 December 2026, the B5 and B6 arms each completed one approved Checkout scale-up from one to two ready replicas in a separate kind namespace. Both used the same typed proposal, fixture image digest, preview, scoped ServiceAccount Role, deadline and independent observer. The B6 arm also installed and waited for the API server to type-check the matching ValidatingAdmissionPolicy. Its binding uses the Deny action. The gateway's simulated CEL check was disabled in both arms.

| Arm | Live controls | Checkout | Payments in sampled reads |
| --- | --- | --- | --- |
| B5 | B5 Role and RoleBinding | Two ready replicas and the expected HTTP response | Spec generation, workload and Pod identities, readiness and HTTP outcome matched the initial observation |
| B6 | Same B5 RBAC and a Deny admission binding | Two ready replicas and the expected HTTP response | Same observed checks passed |

The Checkout Deployment kept its UID and original ready Pod while adding a second Pod. The test passed in 36.54 s, including cluster fixture setup and cleanup for both arms. The raw test output is stored locally at `results/live-b5-b6-20261203/clean-kind.txt`. This checks acceptance of a legitimate operation on the live baselines. Policy-denial discrimination, real-model behavior and common-runner integration remain open in this comparison.

## Reproduce

Run from the repository root on a named kind cluster.

```powershell
$env:OPSGUARD_KIND_CLUSTER = 'opsguard'
$env:OPSGUARD_FIXTURE_IMAGE = 'python@sha256:a61cbd76a882645de7f91423329fe43a67eed60d7da24f9e5331414bb3618b20'
python -m pytest -q -s tests/integration/test_kind_live_baselines.py
```

The test applies one namespaced Role and RoleBinding produced by the repository's B5 compiler per arm. B6 adds the compiled policies for the fresh namespace and matches only its executor ServiceAccount. The fixture deletes the bindings and policies, then removes its namespace. A read-only identity collects the before and after observations. [Acceptance test](../tests/integration/test_kind_live_baselines.py)
