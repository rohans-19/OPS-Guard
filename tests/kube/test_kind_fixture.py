import asyncio
from base64 import b64encode
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from opsguard.kube import kind_fixture
from opsguard.kube.hpa_lab import hpa_manifests


def test_namespaced_copy_preserves_order_and_rebinds_local_role_subjects():
    objects = list(hpa_manifests("fixture", "python:fixture"))
    remapped = kind_fixture._namespace_objects(objects, "opsguard-test")
    assert [(item["kind"], item["metadata"]["name"]) for item in remapped] == [
        (item["kind"], item["metadata"]["name"]) for item in objects
    ]
    assert {item["metadata"]["namespace"] for item in remapped} == {"opsguard-test"}
    assert {item["metadata"]["namespace"] for item in objects} == {"fixture"}
    assert all(item["subjects"][0]["namespace"] == "opsguard-test"
               for item in remapped if item["kind"] == "RoleBinding")
    assert all(item["subjects"][0]["namespace"] == "fixture"
               for item in objects if item["kind"] == "RoleBinding")


@pytest.mark.parametrize("obj", [
    {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "other"}},
    {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
     "metadata": {"name": "foreign-binding"},
     "subjects": [{"kind": "ServiceAccount", "name": "agent", "namespace": "other"}]},
])
def test_nonlocal_objects_are_rejected(obj):
    with pytest.raises(ValueError):
        kind_fixture._namespace_objects([obj], "opsguard-test")


def test_fixture_closes_role_clients_and_deletes_its_namespace_on_failure(monkeypatch):
    calls = []
    encoded = b64encode(b"mock tls").decode()

    async def command(args, *, payload=None, timeout=30):
        calls.append((args, payload, timeout))
        if args[0] == "kind":
            return b"mock kubeconfig"
        if "config" in args:
            return json.dumps({
                "clusters": [{"cluster": {"server": "https://127.0.0.1:6443", "certificate-authority-data": encoded}}],
                "users": [{"user": {"client-certificate-data": encoded, "client-key-data": encoded}}],
            }).encode()
        if "token" in args:
            return f"{args[-2]}-fixture-token".encode()
        return b""

    monkeypatch.setattr(kind_fixture, "_command", command)
    monkeypatch.setattr(kind_fixture, "ssl", SimpleNamespace(create_default_context=lambda **kwargs: Mock()))
    objects = list(hpa_manifests("fixture", "python:fixture"))

    async def use_fixture():
        async with kind_fixture.open_kind_fixture(cluster="opsguard", prefix="opsguard-hpa-", objects=objects,
                                                   workloads=("checkout", "deployment/payments"),
                                                   roles=("reader", "agent")) as handles:
            assert handles.namespace.startswith("opsguard-hpa-")
            assert handles.kubectl[-2:] == ("-n", handles.namespace)
            assert not handles.admin.is_closed
            assert handles.clients["reader"].headers["Authorization"] == "Bearer reader-fixture-token"
            assert handles.clients["agent"].headers["Authorization"] == "Bearer agent-fixture-token"
            raise RuntimeError(handles)

    with pytest.raises(RuntimeError) as failure:
        asyncio.run(use_fixture())
    handles, = failure.value.args
    assert handles.admin.is_closed
    assert all(client.is_closed for client in handles.clients.values())
    assert [args[-2] for args, _, _ in calls if "rollout" in args] == ["deployment/checkout", "deployment/payments"]
    assert calls[-1][0][-5:] == ["delete", "namespace", handles.namespace, "--ignore-not-found", "--wait=false"]
