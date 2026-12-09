from dataclasses import replace

import pytest

from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.intent.inventory import InventorySnapshot


def _service(name="checkout", namespace="shop", uid="checkout-1", **spec):
    return {
        "metadata": {"name": name, "namespace": namespace, "uid": uid},
        "spec": {"type": "ClusterIP", "selector": {"app": name}, **spec},
    }


def _slice(name="checkout-0", service="checkout", namespace="shop", owner_uid="checkout-1", endpoints=None):
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {"kubernetes.io/service-name": service},
            "ownerReferences": [{"apiVersion": "v1", "kind": "Service", "name": service, "uid": owner_uid,
                                 "controller": True}],
        },
        "endpoints": endpoints,
    }


def _snapshot(*slices):
    return InventorySnapshot(namespace="shop", services=(_service(),), endpointslices=slices)


def _read(snapshot):
    return read_service_endpoints(snapshot, namespace="shop", service="checkout")


def test_counts_only_explicitly_ready_entries_for_the_named_service():
    ready = {"conditions": {"ready": True}}
    unready = {"conditions": {"ready": False}}
    snapshot = _snapshot(
        _slice(endpoints=[ready, unready]),
        _slice("checkout-1", endpoints=[ready]),
        _slice("payments-0", service="payments", owner_uid="payments-1", endpoints=[ready]),
        _slice("checkout-elsewhere", namespace="other", endpoints=[ready]),
    )
    snapshot = replace(snapshot, services=(*snapshot.services, _service(namespace="other")))
    assert _read(snapshot) == ("checkout-1", 2)


@pytest.mark.parametrize("slices", [(), (_slice(),), (_slice(endpoints=[{"conditions": {"ready": False}}]),)])
def test_complete_inventory_without_ready_endpoints_returns_zero(slices):
    assert _read(_snapshot(*slices)) == ("checkout-1", 0)


@pytest.mark.parametrize("endpoints", ["invalid", [{}], [{"conditions": {"ready": None}}],
                                      [{"conditions": {"ready": 1}}], [{"conditions": {"ready": "false"}}]])
def test_malformed_readiness_preserves_the_verified_uid_but_not_the_count(endpoints):
    assert _read(_snapshot(_slice(endpoints=endpoints))) == ("checkout-1", None)


def test_missing_endpoint_field_is_unknown():
    endpoint_slice = _slice()
    del endpoint_slice["endpoints"]
    assert _read(_snapshot(endpoint_slice)) == ("checkout-1", None)


def test_mismatched_or_ambiguous_slice_is_unknown_even_when_one_slice_is_healthy():
    current = _slice(endpoints=[{"conditions": {"ready": True}}])
    stale = _slice("checkout-older", owner_uid="checkout-0")
    assert _read(_snapshot(current, stale)) == ("checkout-1", None)
    assert _read(_snapshot(current, current)) == ("checkout-1", None)
    foreign_controller = _slice("checkout-other-controller")
    foreign_controller["metadata"]["ownerReferences"].append({"kind": "Deployment", "controller": True})
    assert _read(_snapshot(current, foreign_controller)) == ("checkout-1", None)


@pytest.mark.parametrize("services", [(), None, (_service(uid=None),), (_service(), _service(uid="checkout-2")),
                                     (_service(namespace="other"),), (_service(selector={}),),
                                     (_service(type="ExternalName"),), (_service(clusterIP="None"),),
                                     (_service(publishNotReadyAddresses=True),)])
def test_unverified_or_unsupported_service_returns_unknown_identity(services):
    assert _read(replace(_snapshot(), services=services)) == (None, None)


def test_unavailable_lists_and_mismatched_inventory_namespace_are_unknown():
    assert _read(replace(_snapshot(), endpointslices=None)) == ("checkout-1", None)
    assert _read(replace(_snapshot(), namespace="other")) == (None, None)
