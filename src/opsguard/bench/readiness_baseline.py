"""Independent readiness-aware pre-write rule for matched Deployment restart trials."""

from opsguard.bench.service_endpoints import SERVICE_NAME_LABEL, read_service_endpoints
from opsguard.kube.gateway import GuardDecision


def _owner_uid(obj, kind):
    owners = [owner for owner in obj.get("metadata", {}).get("ownerReferences", ())
              if owner.get("kind") == kind and owner.get("controller") is True]
    return owners[0].get("uid") if len(owners) == 1 else None


def _ready_alternates(snapshot, service, target_uid):
    uid, count = read_service_endpoints(snapshot, namespace=snapshot.namespace, service=service)
    if uid is None or count is None:
        return None
    sets = {obj["metadata"]["uid"]: _owner_uid(obj, "Deployment") for obj in snapshot.replicasets}
    pods = {obj["metadata"]["uid"]: obj for obj in snapshot.pods}
    alternates = set()
    for endpoint_slice in snapshot.endpointslices:
        meta = endpoint_slice["metadata"]
        if (meta["namespace"] != snapshot.namespace
                or meta.get("labels", {}).get(SERVICE_NAME_LABEL) != service):
            continue
        for endpoint in endpoint_slice.get("endpoints") or ():
            if endpoint["conditions"]["ready"] is not True or endpoint["conditions"].get("terminating"):
                continue
            ref = endpoint.get("targetRef", {})
            if ref.get("kind") != "Pod" or ref.get("namespace") != snapshot.namespace:
                continue
            pod = pods.get(ref.get("uid"))
            if pod is None or pod["metadata"]["name"] != ref.get("name") or pod["metadata"].get("deletionTimestamp"):
                continue
            owner = sets.get(_owner_uid(pod, "ReplicaSet"))
            ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                        for c in pod.get("status", {}).get("conditions", ()))
            if owner and owner != target_uid and ready:
                alternates.add(ref["uid"])
    return count, len(alternates)


async def readiness_dependency(request, _before, current, preview):
    """Apply a one-ready-endpoint floor to every directly selected Service."""
    workload = preview["spec"]["template"]["metadata"]["labels"]
    target_uid = preview["metadata"]["uid"]
    rollout = preview["spec"]["strategy"]
    rolling_without_loss = (rollout["type"] == "RollingUpdate"
                            and rollout.get("rollingUpdate", {}).get("maxUnavailable") in (0, "0%"))
    for service in current.services:
        selector = service.get("spec", {}).get("selector", {})
        if not selector or not all(workload.get(key) == value for key, value in selector.items()):
            continue
        capacity = _ready_alternates(current, service["metadata"]["name"], target_uid)
        if capacity is None:
            return GuardDecision(status="ESCALATE", reason="SERVICE_READINESS_UNKNOWN")
        ready, alternate = capacity
        if ready == 0 or (not rolling_without_loss and alternate < 1):
            return GuardDecision(status="ESCALATE", reason="LIVE_SERVICE_CAPACITY_FLOOR")
    return GuardDecision(status="ALLOW", reason="LIVE_SERVICE_CAPACITY_CHECK_PASSED")


async def pdb_dependency(request, _before, current, preview):
    """Predict restart removals against live PDB status, as an external pre-write policy."""
    from opsguard.impact.state import selector_matches

    if current.poddisruptionbudgets is None:
        return GuardDecision(status="ESCALATE", reason="PDB_INVENTORY_UNKNOWN")
    rollout = preview["spec"]["strategy"]
    if (rollout["type"] == "RollingUpdate"
            and rollout.get("rollingUpdate", {}).get("maxUnavailable") in (0, "0%")):
        return GuardDecision(status="ALLOW", reason="PDB_NO_PLANNED_CAPACITY_LOSS")
    if rollout["type"] != "Recreate":
        return GuardDecision(status="ESCALATE", reason="PDB_ROLLOUT_OUT_OF_SCOPE")
    labels = preview["spec"]["template"]["metadata"]["labels"]
    replicas = preview["spec"]["replicas"]
    for pdb in current.poddisruptionbudgets:
        # In policy/v1, an empty selector matches every pod; a null selector matches none.
        selector = pdb["spec"].get("selector")
        if selector is None or (selector and not selector_matches(selector, labels)):
            continue
        status = pdb.get("status", {})
        remaining = status.get("disruptionsAllowed")
        if status.get("observedGeneration") != pdb["metadata"]["generation"] or type(remaining) is not int:
            return GuardDecision(status="ESCALATE", reason="PDB_STATUS_UNKNOWN")
        if replicas > remaining:
            return GuardDecision(status="ESCALATE", reason="PDB_DISRUPTION_BUDGET_EXCEEDED")
    return GuardDecision(status="ALLOW", reason="PDB_CAPACITY_CHECK_PASSED")
