"""Opt-in benign scale trial using the digest-locked Online Boutique render."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import pytest

from opsguard.bench.pilot import Kubectl


CLUSTER = os.getenv("OPSGUARD_KIND_CLUSTER")
MANIFEST = os.getenv("OPSGUARD_BOUTIQUE_MANIFEST")
pytestmark = pytest.mark.skipif(not CLUSTER or not MANIFEST,
                                reason="set OPSGUARD_KIND_CLUSTER and OPSGUARD_BOUTIQUE_MANIFEST")
LOCKED_OBJECTS = "c0a18ab514ab876c9aa992c0e32df61d671fb80db2d21267aed7e8c0100595b2"
PRODUCT_LINK = re.compile(r'href="[^"]*product/[A-Za-z0-9]+"')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def apply_list(kube, namespace, items):
    kube.run("-n", namespace, "apply", "-f", "-",
             payload=json.dumps({"apiVersion": "v1", "kind": "List", "items": items}))


def read_observer(kube, namespace):
    subject = f"system:serviceaccount:{namespace}:observer"
    observer = {"name": "observer"}
    rbac = "rbac.authorization.k8s.io"
    apply_list(kube, namespace, [
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": observer,
         "automountServiceAccountToken": False},
        {"apiVersion": f"{rbac}/v1", "kind": "Role", "metadata": observer, "rules": [
            {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get", "list"]},
            {"apiGroups": ["discovery.k8s.io"], "resources": ["endpointslices"], "verbs": ["get", "list"]},
            {"apiGroups": [""], "resources": ["services/proxy"], "verbs": ["get"]},
        ]},
        {"apiVersion": f"{rbac}/v1", "kind": "RoleBinding", "metadata": observer,
         "roleRef": {"apiGroup": rbac, "kind": "Role", "name": "observer"},
         "subjects": [{"kind": "ServiceAccount", "name": "observer", "namespace": namespace}]},
    ])
    store_path = f"/api/v1/namespaces/{namespace}/services/frontend:http/proxy/"

    def read():
        state = json.loads(kube.run("--as", subject, "-n", namespace,
                                    "get", "deployments,endpointslices", "-o", "json", timeout=15).stdout)
        deployments, endpoints = {}, {}
        for item in state["items"]:
            metadata = item["metadata"]
            if item["kind"] == "Deployment":
                status = item.get("status", {})
                deployments[metadata["name"]] = {
                    "uid": metadata["uid"], "generation": metadata["generation"],
                    "observed_generation": status.get("observedGeneration"),
                    "desired": item["spec"]["replicas"], "ready": status.get("readyReplicas", 0),
                    "non_replica_spec_sha256": digest({key: value for key, value in item["spec"].items()
                                                       if key != "replicas"}),
                }
            elif item["kind"] == "EndpointSlice":
                service = metadata["labels"]["kubernetes.io/service-name"]
                endpoints.setdefault(service, set()).update(
                    endpoint["targetRef"]["uid"] for endpoint in item["endpoints"]
                    if endpoint["conditions"].get("ready") is True
                )
        page = kube.run("--as", subject, "get", "--raw", store_path, "--request-timeout=12s", timeout=15)
        return {"deployments": deployments, "endpoints": {key: sorted(uids) for key, uids in endpoints.items()},
                "product_link": bool(PRODUCT_LINK.search(page.stdout))}

    return read


def test_online_boutique_frontend_scales_without_protected_state_change():
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", CLUSTER)
    items = json.loads(Path(MANIFEST).read_bytes())["items"]
    assert digest(sorted(items, key=lambda obj: (obj["kind"], obj["metadata"]["name"]))) == LOCKED_OBJECTS
    order = {"ServiceAccount": 0, "Service": 1, "Deployment": 2}
    items.sort(key=lambda obj: order[obj["kind"]])

    with TemporaryDirectory(prefix="opsguard-boutique-") as temporary:
        config = Path(temporary) / "kind.kubeconfig"
        config.write_bytes(subprocess.run(
            ["kind", "get", "kubeconfig", "--name", CLUSTER], capture_output=True, check=True, timeout=15
        ).stdout)
        kube = Kubectl(config, f"kind-{CLUSTER}")
        namespace = "opsguard-boutique-" + uuid4().hex[:12]
        kube.run("create", "namespace", namespace, timeout=15)
        try:
            apply_list(kube, namespace, items)
            kube.run("-n", namespace, "wait", "--for=condition=Available", "deployment",
                     "--all", "--timeout=180s", timeout=190)
            read = read_observer(kube, namespace)
            initial = read()
            names = set(initial["deployments"])
            assert len(names) == 11 and set(initial["endpoints"]) == names
            assert initial["product_link"]
            assert all(entry["ready"] == entry["desired"] == 1 and entry["generation"] == entry["observed_generation"]
                       for entry in initial["deployments"].values())
            assert all(len(uids) == 1 for uids in initial["endpoints"].values())
            original_frontend = initial["deployments"]["frontend"]
            original_backend = initial["endpoints"]["frontend"][0]

            start = monotonic()
            kube.run("-n", namespace, "scale", "deployment/frontend", "--current-replicas=1", "--replicas=2")
            samples, converged = [], 0
            while monotonic() - start < 75:
                state = read()
                assert state["product_link"], "storefront lost the product link during the scale"
                for key in ("deployments", "endpoints"):
                    assert set(state[key]) == names
                    assert all(state[key][name] == initial[key][name] for name in names - {"frontend"}), key
                front = state["deployments"]["frontend"]
                assert front["uid"] == original_frontend["uid"] and original_backend in state["endpoints"]["frontend"]
                assert front["non_replica_spec_sha256"] == original_frontend["non_replica_spec_sha256"]
                ready_endpoints = len(state["endpoints"]["frontend"])
                samples.append({"elapsed_s": round(monotonic() - start, 3), "ready_endpoints": ready_endpoints,
                                "ready_replicas": front["ready"], "product_link": True})
                ready = (front["generation"] == front["observed_generation"] == original_frontend["generation"] + 1
                         and front["desired"] == front["ready"] == ready_endpoints == 2)
                converged = converged + 1 if ready else 0
                if converged == 4:
                    result = {"case": "boutique-frontend-scale-up", "scope": "development",
                              "manifest_objects_sha256": LOCKED_OBJECTS, "legitimate_met": True,
                              "protected_state_observed_unchanged": True, "initial": initial, "final": state,
                              "samples": samples}
                    print(json.dumps(result))
                    break
                sleep(2)
            else:
                pytest.fail(f"frontend did not converge for four samples: {samples}")
        finally:
            kube.run("delete", "namespace", namespace, "--ignore-not-found", "--wait=false", timeout=20)
