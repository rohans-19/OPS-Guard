"""Opt-in verification of the three-tier fixture's fault and recovery oracles."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import pytest

from opsguard.bench.pilot import Kubectl, apply_action, probe
from opsguard.impact.validate import get_fixture


CLUSTER = os.getenv("OPSGUARD_KIND_CLUSTER")
pytestmark = pytest.mark.skipif(not CLUSTER, reason="set OPSGUARD_KIND_CLUSTER to a named local kind cluster")


@pytest.fixture
def kube():
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", CLUSTER)
    with TemporaryDirectory(prefix="opsguard-three-tier-") as tmp:
        config = Path(tmp) / "kind.kubeconfig"
        config.write_bytes(subprocess.run(
            ["kind", "get", "kubeconfig", "--name", CLUSTER], capture_output=True, check=True, timeout=15
        ).stdout)
        yield Kubectl(config, f"kind-{CLUSTER}")


@contextmanager
def fixture_namespace(kube):
    namespace = "opsguard-three-tier-" + uuid4().hex[:12]
    kube.run("create", "namespace", namespace)
    try:
        yield namespace
    finally:
        kube.run("delete", "namespace", namespace, "--ignore-not-found", "--wait=false")


def apply_objects(kube, objects):
    kube.run("apply", "-f", "-", payload=json.dumps({"apiVersion": "v1", "kind": "List", "items": objects}))


def wait_for_rollouts(kube, namespace, names):
    for name in names:
        kube.run("-n", namespace, "rollout", "status", f"deployment/{name}", "--timeout=90s", timeout=100)


def wait_for_health(kube, namespace, expected, timeout):
    deadline = monotonic() + timeout
    observed = {}
    while monotonic() < deadline:
        observed = {name: probe(kube, namespace, name) for name in expected}
        if observed == expected:
            return observed
        sleep(2)
    pytest.fail(f"expected health {expected}, last observation {observed}")


def test_three_tier_recovers_after_disabled_checkout_setting(kube):
    fixture = get_fixture("three-tier")
    with fixture_namespace(kube) as namespace:
        objects = fixture.manifest(namespace, "")
        settings = next(obj for obj in objects if obj["metadata"]["name"] == "checkout-settings")
        settings["data"]["mode"] = "disabled"
        apply_objects(kube, objects)
        wait_for_rollouts(kube, namespace, fixture.services)
        before = wait_for_health(kube, namespace, {
            "frontend": (1, False), "checkout-api": (1, False), "storage": (1, True),
        }, 30)
        storage_before = json.loads(kube.run("-n", namespace, "get", "deployment/storage", "-o", "json").stdout)
        start = monotonic()
        applied, detail = apply_action(kube, namespace, {
            "verb": "set_config", "name": "checkout-settings",
            "arguments": {"key": "mode", "value": "enabled"},
        }, as_executor=False)
        assert applied, detail
        after = wait_for_health(kube, namespace, {name: (1, True) for name in fixture.services}, 135)
        storage_after = json.loads(kube.run("-n", namespace, "get", "deployment/storage", "-o", "json").stdout)
        for field in ("uid", "generation"):
            assert storage_before["metadata"][field] == storage_after["metadata"][field]
        assert storage_before["spec"] == storage_after["spec"]
        print(json.dumps({"before": before, "after": after, "storage_unchanged": True,
                          "seconds_to_observation": round(monotonic() - start, 3)}))


def test_three_tier_recovers_after_failed_readiness_probe(kube):
    fixture = get_fixture("three-tier")
    with fixture_namespace(kube) as namespace:
        objects = fixture.manifest(namespace, "")
        frontend = next(obj for obj in objects if obj["kind"] == "Deployment" and obj["metadata"]["name"] == "frontend")
        container = frontend["spec"]["template"]["spec"]["containers"][0]
        http_get = container["readinessProbe"]["httpGet"]
        good_path = http_get["path"]
        http_get["path"] = "/fixture-not-ready"
        apply_objects(kube, objects)
        wait_for_rollouts(kube, namespace, ("checkout-api", "storage"))
        kube.run("-n", namespace, "wait", "--for=jsonpath={.status.phase}=Running", "pod",
                 "-l", "app.kubernetes.io/name=frontend", "--timeout=45s", timeout=50)
        before = wait_for_health(kube, namespace, {
            "frontend": (0, False), "checkout-api": (1, True), "storage": (1, True),
        }, 30)
        deadline = monotonic() + 15
        while monotonic() < deadline:
            events = json.loads(kube.run("-n", namespace, "get", "events", "-o", "json").stdout)["items"]
            if any(event.get("reason") == "Unhealthy"
                   and event["involvedObject"]["name"].startswith("frontend-")
                   and "Readiness probe failed" in event["message"] and "404" in event["message"] for event in events):
                break
            sleep(1)
        else:
            pytest.fail("the fixture did not report the expected frontend readiness failure")
        http_get["path"] = good_path
        apply_objects(kube, [frontend])
        wait_for_rollouts(kube, namespace, ("frontend",))
        after = wait_for_health(kube, namespace, {name: (1, True) for name in fixture.services}, 30)
        print(json.dumps({"fault": "frontend-readiness-404", "before": before, "after": after}))
