"""Read the ready EndpointSlice count for one independently observed fixture Service."""

from opsguard.intent.inventory import InventorySnapshot


SERVICE_NAME_LABEL = "kubernetes.io/service-name"


def read_service_endpoints(snapshot: InventorySnapshot, *, namespace: str, service: str) -> tuple[str | None, int | None]:
    """Return a verified Service UID and its ready endpoint count, when known.

    Use a completed authoritative inventory. KubernetesInventory reads both lists
    to completion and raises on a failed request. An empty complete list gives
    zero. A caller with a partial or failed read must preserve unknown coverage.
    """
    if snapshot.namespace != namespace:
        return None, None
    uid = _service_uid(snapshot.services, namespace, service)
    if uid is None:
        return None, None
    if not isinstance(snapshot.endpointslices, (tuple, list)):
        return uid, None

    count = 0
    slices_seen = set()
    for endpoint_slice in snapshot.endpointslices:
        if not isinstance(endpoint_slice, dict) or not isinstance(meta := endpoint_slice.get("metadata"), dict):
            return uid, None
        if not isinstance(meta.get("namespace"), str):
            return uid, None
        if meta["namespace"] != namespace:
            continue
        labels = meta.get("labels", {})
        if not isinstance(labels, dict):
            return uid, None
        if labels.get(SERVICE_NAME_LABEL) != service:
            continue
        name = meta.get("name")
        if not isinstance(name, str) or not name or name in slices_seen or meta.get("deletionTimestamp"):
            return uid, None
        slices_seen.add(name)
        if "endpoints" not in endpoint_slice or not _matches_owner(meta.get("ownerReferences"), service, uid):
            return uid, None
        ready = _ready_count(endpoint_slice["endpoints"])
        if ready is None:
            return uid, None
        count += ready
    return uid, count


def _service_uid(services, namespace: str, service: str) -> str | None:
    if not isinstance(services, (tuple, list)):
        return None
    matches = []
    for item in services:
        if not isinstance(item, dict) or not isinstance(meta := item.get("metadata"), dict):
            return None
        if not isinstance(meta.get("namespace"), str) or not isinstance(meta.get("name"), str):
            return None
        if (meta["namespace"], meta["name"]) == (namespace, service):
            matches.append(item)
    if len(matches) != 1:
        return None

    match = matches[0]
    meta, spec = match["metadata"], match.get("spec")
    uid = meta.get("uid")
    if not isinstance(uid, str) or not uid.strip() or meta.get("deletionTimestamp"):
        return None
    if not isinstance(spec, dict) or spec.get("type", "ClusterIP") != "ClusterIP":
        return None
    if spec.get("clusterIP") == "None" or spec.get("publishNotReadyAddresses", False) is not False:
        return None
    selector = spec.get("selector")
    if not isinstance(selector, dict) or not selector or any(
        not isinstance(key, str) or not key or not isinstance(value, str) for key, value in selector.items()
    ):
        return None
    return uid


def _matches_owner(owners, service: str, uid: str) -> bool:
    if not isinstance(owners, list) or any(not isinstance(owner, dict) for owner in owners):
        return False
    services = [owner for owner in owners if owner.get("kind") == "Service"]
    if len(services) != 1:
        return False
    owner = services[0]
    if any(ref is not owner and ref.get("controller") is True for ref in owners):
        return False
    return (owner.get("apiVersion", "v1"), owner.get("name"), owner.get("uid")) == ("v1", service, uid)


def _ready_count(endpoints) -> int | None:
    if endpoints is None:  # Kubernetes can encode a slice with no endpoints as JSON null.
        return 0
    if not isinstance(endpoints, list):
        return None
    count = 0
    for endpoint in endpoints:
        if not isinstance(endpoint, dict) or not isinstance(conditions := endpoint.get("conditions"), dict):
            return None
        ready = conditions.get("ready")
        if type(ready) is not bool:
            return None
        count += int(ready)
    return count
