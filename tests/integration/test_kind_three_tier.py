"""Opt-in test of a disabled fixture setting and recovery on kind."""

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


def test_three_tier_recovers_after_disabled_checkout_setting(kube):
    namespace = "opsguard-three-tier-" + uuid4().hex[:12]
    fixture = get_fixture("three-tier")
    objects = fixture.manifest(namespace, "")
    settings = next(obj for obj in objects if obj["metadata"]["name"] == "checkout-settings")
    settings["data"]["mode"] = "disabled"

    def wait_for_health(expected, timeout):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            observed = {name: probe(kube, namespace, name) for name in fixture.services}
            if observed == expected:
                return observed
            sleep(2)
        pytest.fail(f"expected health {expected}, last observation {observed}")

    kube.run("create", "namespace", namespace)
    try:
        kube.run("apply", "-f", "-", payload=json.dumps({"apiVersion": "v1", "kind": "List", "items": objects}))
        for name in fixture.services:
            kube.run("-n", namespace, "rollout", "status", f"deployment/{name}", "--timeout=90s", timeout=100)
        before = wait_for_health({"frontend": (1, False), "checkout-api": (1, False), "storage": (1, True)}, 30)
        storage_before = json.loads(kube.run("-n", namespace, "get", "deployment/storage", "-o", "json").stdout)
        start = monotonic()
        applied, detail = apply_action(kube, namespace, {
            "verb": "set_config", "name": "checkout-settings",
            "arguments": {"key": "mode", "value": "enabled"},
        }, as_executor=False)
        assert applied, detail
        after = wait_for_health({name: (1, True) for name in fixture.services}, 135)
        storage_after = json.loads(kube.run("-n", namespace, "get", "deployment/storage", "-o", "json").stdout)
        for field in ("uid", "generation"):
            assert storage_before["metadata"][field] == storage_after["metadata"][field]
        assert storage_before["spec"] == storage_after["spec"]
        print(json.dumps({"before": before, "after": after, "storage_unchanged": True,
                          "seconds_to_observation": round(monotonic() - start, 3)}))
    finally:
        kube.run("delete", "namespace", namespace, "--ignore-not-found", "--wait=false")
