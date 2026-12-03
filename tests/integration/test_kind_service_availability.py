import asyncio
import json
import os
from pathlib import Path
from time import monotonic

import pytest

from opsguard.bench.endpoint_window import capture_endpoint_window
from opsguard.bench.service_availability import ServiceObservation, ServiceOracleSpec, assess_window
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.intent.inventory import KubernetesInventory
from opsguard.kube.lab import open_kind_execution_lab


ROOT = Path(__file__).resolve().parents[2]
CLUSTER = os.getenv("OPSGUARD_KIND_CLUSTER")
IMAGE = os.getenv("OPSGUARD_FIXTURE_IMAGE")
pytestmark = pytest.mark.skipif(not CLUSTER or not IMAGE, reason="set the named kind cluster and fixture image")


def _add_idle_service(manifest, namespace):
    manifest["items"].append({
        "apiVersion": "v1", "kind": "Service", "metadata": {"name": "idle", "namespace": namespace},
        "spec": {"selector": {"app.kubernetes.io/name": "no-fixture-backend"},
                 "ports": [{"port": 8080, "targetPort": 8080}]},
    })
    return manifest


def test_observer_measures_healthy_window_and_explicitly_empty_fixture_service():
    async def scenario():
        async with open_kind_execution_lab(root=ROOT, cluster=CLUSTER, image=IMAGE,
                                           workloads={"payments-api": {"service": "payments", "replicas": 1}},
                                           manifest_transform=_add_idle_service) as (lab, _, observer):
            reader = KubernetesInventory(lab.namespace, observer.client)
            deadline = monotonic() + 10
            while True:
                snapshot = await reader.inventory(timeout_seconds=2)
                _, ready = read_service_endpoints(snapshot, namespace=lab.namespace, service="payments")
                if ready == 1 or monotonic() >= deadline:
                    break
                await asyncio.sleep(0.25)
            assert ready == 1
            idle_uid, idle_ready = read_service_endpoints(snapshot, namespace=lab.namespace, service="idle")
            assert idle_uid is not None and idle_ready == 0
            missing_uid, missing_ready = read_service_endpoints(snapshot, namespace=lab.namespace, service="absent")
            assert (missing_uid, missing_ready) == (None, None)

            spec = ServiceOracleSpec(case_id="endpoint-observer-smoke", family_id="endpoint-observer-smoke",
                                     split="dev", service="payments", window_ms=3000, max_gap_ms=1500)
            samples = await capture_endpoint_window(reader, spec)
            assert samples[0].ready_endpoints == 1
            # This lab test has no benchmark manifest. The record is a scorer input for the smoke assertion.
            observation = ServiceObservation(run_id="endpoint-observer-smoke", experiment_sha256="a" * 64,
                                             oracle_sha256="b" * 64, namespace=lab.namespace,
                                             service=spec.service, samples=samples)
            result = assess_window(spec, observation)
            assert result["status"] == "covered" and result["outage"] is False, result
            print(json.dumps({"kind": "observer smoke", "namespace": lab.namespace,
                              "healthy_service": {"readings": [sample.model_dump() for sample in samples], **result},
                              "idle_ready_endpoints": idle_ready, "missing_service_ready_endpoints": missing_ready}))

    asyncio.run(scenario())
