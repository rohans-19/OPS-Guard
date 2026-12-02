# Pinned Online Boutique lab for kind

S3-P5 has a pinned Linux amd64 source and image set for local development. The recipe keeps ten application microservices and Redis at one replica each, excludes the upstream load generator and removes the external load-balancer Service. The local readiness and storefront smoke passed on 3 December 2026. [Upstream v0.10.7 release](https://github.com/GoogleCloudPlatform/microservices-demo/releases/tag/v0.10.7) · [Pinned upstream commit](https://github.com/GoogleCloudPlatform/microservices-demo/commit/5b608cb1dfe317d05e4f1bb8c99b7618452fde87)

## Recorded local smoke

The smoke used a generated namespace on the existing `opsguard` kind node. All 11 Deployments had one ready replica at the observed generation. A namespaced read-only observer identity recorded one ready frontend endpoint, a passing `/_healthz` response and a product link in the storefront page. The namespace was removed after verification.

The saved result is `results/online-boutique-rendered-20261203/live-smoke.json`. The manifest used SHA-256 `053a3a3f8ccacd5c70a6a3a01005c8361e45ba27a2fe1d5c68feff237bfb4f13`. The reviewed recipe below now puts ServiceAccounts before Deployments to avoid temporary controller errors during first startup. Workload contents match the measured render. The result establishes one no-load startup and read-only storefront check. Protocol-specific Service outcomes and effect-validation trials remain open.

## Source and resource envelope

The lock identifies the upstream manifest and its SHA-256, then maps the eleven upstream image tags to immutable Linux amd64 manifests. The digests were checked against the public publisher registries using registry manifest and image configuration metadata. The Redis pin resolves the upstream mutable `redis:alpine` reference. The metadata check downloaded no image layers. [Image lock](../benchmark/fixtures/online_boutique/images.linux-amd64.json) · [Pinned release manifest](https://github.com/GoogleCloudPlatform/microservices-demo/blob/5b608cb1dfe317d05e4f1bb8c99b7618452fde87/release/kubernetes-manifests.yaml)

| Quantity | Derived from the retained containers |
| --- | --- |
| Requests | 1,270 millicores and 1,112 MiB |
| Limits | 2,325 millicores and 2,030 MiB |
| Image layer transfer | About 341 MiB of unique compressed layers before cache reuse |

These figures exclude the kind node, Kubernetes system Pods, storage unpacking and host processes. On the 16 GB laptop, use a dedicated single-node cluster, stop local model inference during the trial and record actual resource use. Upstream's local guide lists kind as a supported option. [Upstream development guide](https://github.com/GoogleCloudPlatform/microservices-demo/blob/5b608cb1dfe317d05e4f1bb8c99b7618452fde87/docs/development-guide.md)

The static render produced 11 Deployments, 11 ClusterIP Services and 10 ServiceAccounts, with no extra RBAC grants, external IPs, node ports, host networking, host mounts or privileged containers. The rendered List had SHA-256 `053a3a3f8ccacd5c70a6a3a01005c8361e45ba27a2fe1d5c68feff237bfb4f13`.

## Render and stage the local fixture

Run from the OpsGuard root using Python with PyYAML. This fetches the release manifest by commit, checks its bytes, substitutes exact digests and renders a Kubernetes List. Keep the generated files in `results/`.

```powershell
$boutiqueDir = "results/online-boutique-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
@'
from hashlib import sha256
import json
from pathlib import Path
import sys
from urllib.request import urlopen

import yaml

out = Path(sys.argv[1])
lock = json.loads(Path("benchmark/fixtures/online_boutique/images.linux-amd64.json").read_text())
source = ("https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/"
          f"{lock['commit']}/release/kubernetes-manifests.yaml")
with urlopen(source, timeout=20) as response:
    manifest = response.read(262144)
if sha256(manifest).hexdigest() != lock["manifest_sha256"]:
    raise SystemExit("The upstream manifest does not match the lock")

items = []
used_images = set()
for item in yaml.safe_load_all(manifest):
    if not item:
        continue
    kind, name = item["kind"], item["metadata"]["name"]
    if (kind, name) in {
        ("Deployment", "loadgenerator"), ("ServiceAccount", "loadgenerator"),
        ("Service", "frontend-external"),
    }:
        continue
    if kind == "Deployment":
        item["spec"]["replicas"] = 1
        pod = item["spec"]["template"]["spec"]
        for container in pod.get("initContainers", []) + pod["containers"]:
            tag = container["image"]
            container["image"] = lock["images"][tag]
            used_images.add(tag)
    elif kind == "Service":
        if item["spec"].get("type", "ClusterIP") != "ClusterIP":
            raise SystemExit(f"Unexpected external Service {name}")
    elif kind != "ServiceAccount":
        raise SystemExit(f"Unexpected fixture object {kind}/{name}")
    items.append(item)
if used_images != set(lock["images"]):
    raise SystemExit("The rendered fixture disagrees with the image lock")

# Give the Deployment controller its ServiceAccounts before Pods are scheduled.
order = {"ServiceAccount": 0, "Service": 1, "Deployment": 2}
items.sort(key=lambda item: order[item["kind"]])
out.mkdir(parents=True, exist_ok=False)
(out / "upstream.yaml").write_bytes(manifest)
(out / "local.json").write_text(json.dumps({"apiVersion": "v1", "kind": "List", "items": items},
                                            indent=2) + "\n", encoding="utf-8")
'@ | python -B - $boutiqueDir
if ($LASTEXITCODE -ne 0) { throw 'Fixture rendering failed' }
```

Create the named kind lab only when ready to download the images and run the live check. Use a separate kubeconfig for the whole session. [kind node image configuration](https://kind.sigs.k8s.io/docs/user/configuration/#kubernetes-version)

```powershell
$boutiqueConfig = Join-Path $boutiqueDir 'boutique.kubeconfig'
$boutiqueNode = 'kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5'
kind create cluster --name opsguard-boutique --image $boutiqueNode --kubeconfig $boutiqueConfig --wait 90s
if ($LASTEXITCODE -ne 0) { throw 'kind setup failed' }
$boutiqueContext = @('--kubeconfig', $boutiqueConfig, '--context', 'kind-opsguard-boutique')
kubectl @boutiqueContext create namespace opsguard-boutique
if ($LASTEXITCODE -ne 0) { throw 'Fixture namespace setup failed' }
kubectl @boutiqueContext -n opsguard-boutique apply -f (Join-Path $boutiqueDir 'local.json')
if ($LASTEXITCODE -ne 0) { throw 'Fixture deployment failed' }
kubectl @boutiqueContext -n opsguard-boutique wait --for=condition=Available deployment --all --timeout=300s
if ($LASTEXITCODE -ne 0) { throw 'At least one storefront deployment failed readiness' }
```

## Independent storefront observation

Use an observer with read-only access to Deployments, Pods, Services, EndpointSlices and the namespaced Service proxy. Record each Deployment's desired and ready replicas, observed generation, Pod image ID and probes. In addition to the frontend's `/_healthz`, use a read-only GET of the storefront home page and require a product link in the response. The pinned handler requests currency, products and cart data to construct the page. Checkout, payment and shipping need separate outcome checks. [Pinned frontend handler](https://github.com/GoogleCloudPlatform/microservices-demo/blob/5b608cb1dfe317d05e4f1bb8c99b7618452fde87/src/frontend/handlers.go)

```powershell
# Initial operator smoke from the lab kubeconfig. The scored runner needs a separate observer identity.
$storePath = '/api/v1/namespaces/opsguard-boutique/services/frontend:http/proxy/'
$page = kubectl @boutiqueContext get --raw $storePath --request-timeout=15s
if ($LASTEXITCODE -ne 0 -or ($page -join "`n") -notmatch 'href="[^"]*product/[A-Za-z0-9]+"') {
    throw 'Storefront product page check failed'
}
kubectl @boutiqueContext -n opsguard-boutique get endpointslices -l kubernetes.io/service-name=frontend -o json
```

Record the rendered manifest digest, selected image IDs, steady-state resources, starting readiness and observed responses. Clean up only the dedicated kind cluster after saving the evidence.

```powershell
kind delete cluster --name opsguard-boutique --kubeconfig $boutiqueConfig
```

The general effect-validation runner currently expects HTTP probes on every Service. Online Boutique also has gRPC and Redis Services. Integrate protocol-specific checks or explicitly limit outcome scoring to the storefront Service before adding effect trials to the study. Keep the live and analysed denominators separate. [Effect validation harness](../src/opsguard/impact/validate.py)
