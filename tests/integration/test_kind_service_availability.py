import asyncio
import json
import os
from pathlib import Path
from time import monotonic

import pytest

from opsguard.bench.endpoint_window import EndpointWindow, capture_endpoint_window
from opsguard.bench.service_availability import (
    ENDPOINT_READINESS_OR_HTTP, ServiceObservation, ServiceOracleSpec, assess_window,
)
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.bench.service_health import ServiceHealthProbe
from opsguard.intent.inventory import KubernetesInventory, ServiceEndpointInventory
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


def _configure_health_fixture(manifest, _namespace):
    for item in manifest["items"]:
        if item["kind"] == "Deployment" and item["metadata"]["name"] == "diagnostic-api":
            item["spec"]["template"]["spec"]["containers"][0]["env"].append({
                "name": "FIXTURE_HEALTH", "value": "unhealthy",
            })
    return manifest


def test_independent_probe_distinguishes_application_health_from_unknown_proxy_response():
    async def scenario():
        workloads = {name + "-api": {"service": name, "replicas": 1} for name in ("payments", "diagnostic")}
        async with open_kind_execution_lab(root=ROOT, cluster=CLUSTER, image=IMAGE, workloads=workloads,
                                           manifest_transform=_configure_health_fixture) as (lab, _, observer):
            unhealthy_fixture = ServiceHealthProbe(lab.namespace, "diagnostic", observer.client)
            missing_service = ServiceHealthProbe(lab.namespace, "absent", observer.client)
            inventory = ServiceEndpointInventory(lab.namespace, "diagnostic", observer.client)
            deadline = monotonic() + 10
            while True:
                snapshot = await inventory.inventory(timeout_seconds=2)
                _, ready = read_service_endpoints(snapshot, namespace=lab.namespace, service="diagnostic")
                application_health = await unhealthy_fixture.healthy(timeout_seconds=2)
                if (ready == 1 and application_health is False) or monotonic() >= deadline:
                    break
                await asyncio.sleep(0.25)
            assert ready == 1
            assert application_health is False
            assert await missing_service.healthy(timeout_seconds=2) is None

            spec = ServiceOracleSpec(case_id="health-observer-smoke", family_id="health-observer-smoke",
                                     split="dev", service="payments", window_ms=3000, max_gap_ms=1500,
                                     endpoint=ENDPOINT_READINESS_OR_HTTP)
            recorder = EndpointWindow.for_fixture_service(lab.namespace, observer.client, spec)
            try:
                await recorder.start()
                assert recorder.baseline_healthy
                await recorder.finish()
            finally:
                await recorder.close()
            observation = ServiceObservation(run_id="health-observer-smoke", experiment_sha256="a" * 64,
                                             oracle_sha256="b" * 64, namespace=lab.namespace,
                                             service=spec.service, samples=tuple(recorder.samples))
            result = assess_window(spec, observation)
            assert result["status"] == "covered" and result["outage"] is False, result
            print(json.dumps({"kind": "HTTP observer smoke", "namespace": lab.namespace,
                              "healthy_series_samples": len(recorder.samples), "coverage": result,
                              "diagnostic_ready_endpoints": ready, "diagnostic_http_healthy": application_health,
                              "missing_http_healthy": None}))

    asyncio.run(scenario())
