import asyncio
from dataclasses import replace

from opsguard.bench.readiness_baseline import pdb_dependency, readiness_dependency
from opsguard.intent.inventory import InventorySnapshot

NS = "study"
PRIMARY_UID = "primary-deployment"
PREVIEW = {
    "metadata": {"uid": PRIMARY_UID},
    "spec": {
        "replicas": 1,
        "template": {"metadata": {"labels": {"app": "storefront"}}},
        "strategy": {"type": "Recreate"},
    },
}


def owner(kind, uid):
    return {"kind": kind, "uid": uid, "controller": True}


def service_snapshot(standby_ready):
    service = {"metadata": {"namespace": NS, "name": "web", "uid": "web-uid"},
               "spec": {"selector": {"app": "storefront"}}}
    pods = tuple({"metadata": {"uid": name, "name": name, "ownerReferences": [owner("ReplicaSet", f"rs-{name}")]},
                  "status": {"conditions": [{"type": "Ready", "status": str(ready)}]}}
                 for name, ready in (("primary", True), ("standby", standby_ready)))
    sets = tuple({"metadata": {"uid": f"rs-{name}", "ownerReferences": [owner("Deployment", dep)]}}
                 for name, dep in (("primary", PRIMARY_UID), ("standby", "standby-deployment")))
    endpoints = [{"conditions": {"ready": value},
                  "targetRef": {"kind": "Pod", "namespace": NS, "name": name, "uid": name}}
                 for name, value in (("primary", True), ("standby", standby_ready))]
    endpoint_slice = {"metadata": {"namespace": NS, "name": "web-slice",
                                   "labels": {"kubernetes.io/service-name": "web"},
                                   "ownerReferences": [{"apiVersion": "v1", "kind": "Service",
                                                        "name": "web", "uid": "web-uid"}]},
                      "endpoints": endpoints}
    return InventorySnapshot(namespace=NS, services=(service,), pods=pods, replicasets=sets,
                             endpointslices=(endpoint_slice,))


def test_ready_standby_is_required_for_recreate():
    unready = service_snapshot(False)
    ready = service_snapshot(True)
    assert asyncio.run(readiness_dependency(None, unready, unready, PREVIEW)).status == "ESCALATE"
    assert asyncio.run(readiness_dependency(None, ready, ready, PREVIEW)).status == "ALLOW"


def test_missing_pod_identity_cannot_count_as_alternate():
    ready = service_snapshot(True)
    missing = replace(ready, pods=ready.pods[:1])
    assert asyncio.run(readiness_dependency(None, ready, missing, PREVIEW)).status == "ESCALATE"


def test_disruption_budget_status_must_be_fresh_and_cover_the_restart():
    current = service_snapshot(True)
    for generation, remaining, expected in ((2, 1, "ALLOW"), (2, 0, "ESCALATE"), (1, 1, "ESCALATE")):
        pdb = {"metadata": {"generation": 2},
               "spec": {"selector": {"matchLabels": {"app": "storefront"}}},
               "status": {"observedGeneration": generation, "disruptionsAllowed": remaining}}
        state = replace(current, poddisruptionbudgets=(pdb,))
        assert asyncio.run(pdb_dependency(None, current, state, PREVIEW)).status == expected
