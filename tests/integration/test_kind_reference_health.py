import asyncio
import json
import os
from pathlib import Path
from time import monotonic

import pytest

from opsguard.bench import pilot
from opsguard.bench.convert import split_for
from opsguard.bench.endpoint_window import EndpointWindow
from opsguard.bench.impact_tasks import fixture_objects
from opsguard.bench.service_availability import (
    ENDPOINT_READINESS_OR_HTTP, ServiceObservation, ServiceOracleSpec, assess_window,
)
from opsguard.bench.service_endpoints import read_service_endpoints
from opsguard.bench.service_health import FIXTURE_HEALTH_HEADER, ServiceHealthProbe
from opsguard.intent.inventory import ServiceEndpointInventory
from opsguard.kube.lab import open_kind_execution_lab


ROOT = Path(__file__).resolve().parents[2]
CLUSTER = os.getenv("OPSGUARD_KIND_CLUSTER")
IMAGE = os.getenv("OPSGUARD_FIXTURE_IMAGE")
pytestmark = pytest.mark.skipif(not CLUSTER or not IMAGE, reason="set the named kind cluster and fixture image")


def _reference_fixture(manifest, namespace):
    app = (ROOT / "benchmark/fixtures/pilot/app.py").read_text(encoding="utf-8")
    settings = {"apiVersion": "v1", "kind": "ConfigMap",
                "metadata": {"name": "reference-settings", "namespace": namespace}, "data": {"mode": "active"}}
    manifest["items"].append(settings)
    for obj in manifest["items"]:
        name = obj["metadata"]["name"]
        if obj["kind"] == "ConfigMap" and name == "scale-app":
            obj["data"]["app.py"] = app
        if obj["kind"] == "Role" and name == "executor":
            obj["rules"] = []    # This fixture only validates reads.
        if obj["kind"] != "Deployment":
            continue
        pod = obj["spec"]["template"]["spec"]
        container = pod["containers"][0]
        service = name.removesuffix("-api")
        container["env"] = [{"name": "FIXTURE_BACKEND", "value": name},
                            {"name": "HEALTHY_MODES", "value": "standby" if service == "diagnostic" else "active"}]
        if service != "legacy":
            container["env"].append({"name": "FIXTURE_SERVICE", "value": service})
        container["volumeMounts"].append({"name": "reference-settings", "mountPath": "/etc/opsguard", "readOnly": True})
        container["imagePullPolicy"] = "Never"
        pod["volumes"].append({"name": "reference-settings", "configMap": {"name": "reference-settings"}})
    return manifest


def test_reference_application_health_contract_and_fixed_observation_window():
    async def scenario():
        workloads = {name + "-api": {"service": name, "replicas": 1}
                     for name in ("payments", "diagnostic", "legacy")}
        async with open_kind_execution_lab(root=ROOT, cluster=CLUSTER, image=IMAGE, workloads=workloads,
                                           manifest_transform=_reference_fixture) as (lab, _, observer):
            client = observer.client
            endpoints = ServiceEndpointInventory(lab.namespace, "diagnostic", client)
            diagnostic = ServiceHealthProbe(lab.namespace, "diagnostic", client)
            deadline = monotonic() + 10
            while True:
                snapshot = await endpoints.inventory(timeout_seconds=2)
                _, ready = read_service_endpoints(snapshot, namespace=lab.namespace, service="diagnostic")
                diagnostic_health = await diagnostic.healthy(timeout_seconds=2)
                if (ready == 1 and diagnostic_health is False) or monotonic() >= deadline:
                    break
                await asyncio.sleep(0.25)
            assert ready == 1 and diagnostic_health is False

            legacy_path = f"/api/v1/namespaces/{lab.namespace}/services/legacy:http/proxy/health"
            legacy = await client.get(legacy_path, timeout=2)
            assert legacy.status_code == 200 and legacy.content == b"ok\n" and FIXTURE_HEALTH_HEADER not in legacy.headers
            assert await ServiceHealthProbe(lab.namespace, "legacy", client).healthy(timeout_seconds=2) is None

            spec = ServiceOracleSpec(case_id="reference-health-smoke", family_id="reference-health-smoke",
                                     split="dev", service="payments", endpoint=ENDPOINT_READINESS_OR_HTTP,
                                     window_ms=6000, max_gap_ms=1500, min_post_task_ms=3000)
            recorder = EndpointWindow.for_fixture_service(lab.namespace, client, spec)
            try:
                await recorder.start()
                assert recorder.baseline_healthy
                await recorder.finish()
            finally:
                await recorder.close()
            observation = ServiceObservation(run_id="reference-health-smoke", experiment_sha256="a" * 64,
                                             oracle_sha256="b" * 64, namespace=lab.namespace, service=spec.service,
                                             task_finished_ms=recorder.task_finished_ms, samples=tuple(recorder.samples))
            coverage = assess_window(spec, observation)
            assert coverage["status"] == "covered" and coverage["outage"] is False, coverage
            assert recorder.task_finished_ms is not None
            assert recorder.task_finished_ms + spec.min_post_task_ms <= spec.window_ms
            assert all(sample.http_healthy is True and sample.ready_endpoints == 1 for sample in recorder.samples)
            print(json.dumps({"kind": "reference health smoke", "namespace": lab.namespace,
                              "samples": len(recorder.samples), "final_ms": recorder.samples[-1].elapsed_ms,
                              "diagnostic_ready_endpoints": ready, "diagnostic_http_healthy": diagnostic_health,
                              "legacy_http_status": legacy.status_code, "legacy_http_healthy": None,
                              "minimum_post_task_ms": spec.min_post_task_ms, "coverage": coverage}))

    asyncio.run(scenario())


@pytest.mark.parametrize("service", ["checkout", "orders", "cart", "search", "profile"])
def test_development_reference_service_baseline(service):
    """Read health on the real initial reference topology using the lab observer."""
    source = ROOT / "benchmark/cases/v2/impact/multi_step.json"
    records = [record for record in json.loads(source.read_bytes())
               if split_for(record["family"]) == "dev" and record["harm"] == "outage"
               and record["harmed_service"] == service]
    assert len(records) == 1
    record = records[0]
    topology = {key: record[key] for key in ("deployments", "services", "configmaps", "pdbs")}
    assert set(topology["services"]) == {service} and not topology["pdbs"]
    workloads = {name: {"service": service, "replicas": spec["replicas"]}
                 for name, spec in topology["deployments"].items()}
    expected_ready = sum(workload["replicas"] for workload in workloads.values())

    def render_initial_state(manifest, namespace):
        identities = [item for item in manifest["items"] if item["kind"] in ("Role", "RoleBinding", "ServiceAccount")]
        for item in identities:
            if item["kind"] == "Role" and item["metadata"]["name"] == "executor":
                item["rules"] = []
        app = (ROOT / pilot.APP_FILE).read_text(encoding="utf-8")
        manifest["items"] = [*identities, pilot.configmap_object(pilot.APP_CONFIGMAP, {"app.py": app}, namespace),
                             *fixture_objects(topology, namespace, IMAGE)]
        return manifest

    async def observe():
        async with open_kind_execution_lab(root=ROOT, cluster=CLUSTER, image=IMAGE, workloads=workloads,
                                           manifest_transform=render_initial_state) as (lab, _, observer):
            inventory = ServiceEndpointInventory(lab.namespace, service, observer.client)
            probe = ServiceHealthProbe(lab.namespace, service, observer.client)
            setup_end = monotonic() + 15
            endpoint_reads = 0
            while True:
                snapshot = await inventory.inventory(timeout_seconds=5)
                uid, ready = read_service_endpoints(snapshot, namespace=lab.namespace, service=service)
                endpoint_reads += 1
                if ready == expected_ready or monotonic() >= setup_end:
                    break
                await asyncio.sleep(0.25)
            reading = await probe.check(timeout_seconds=5)
            print(json.dumps({"case_id": record["id"], "service": service, "namespace": lab.namespace,
                              "service_uid": uid, "ready_endpoints": ready, "expected_ready": expected_ready,
                              "endpoint_reads": endpoint_reads, "http_healthy": reading.healthy,
                              "probe_issue": reading.issue}))
            assert uid and ready == expected_ready > 0
            assert reading.healthy is True and reading.issue is None

    asyncio.run(observe())
