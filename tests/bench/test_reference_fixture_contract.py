from copy import deepcopy
import json

import pytest

from opsguard.bench.h3_readiness import REFERENCE_SOURCES, main
from opsguard.bench.impact_tasks import fixture_objects
from opsguard.bench.reference_fixture_contract import development_fixture_contract, inspect_fixture_service


def _initial_topology():
    return {"services": {"store": {"app": "store"}}, "configmaps": {}, "pdbs": {},
            "deployments": {name: {"replicas": 1, "labels": {"app": label}} for name, label in
                            (("store-stable", "store"), ("store-canary", "store"), ("inventory", "inventory"))}}


def _objects():
    objects = fixture_objects(_initial_topology(), namespace="demo")
    for item in objects:
        if item["kind"] == "Deployment":
            app = item["spec"]["template"]["spec"]["containers"][0]
            app["env"].append({"name": "FIXTURE_SERVICE", "value": "store"})
    return objects


def test_qualified_static_routing_checks_all_matching_templates_in_namespace():
    objects = _objects()
    other = deepcopy(objects[0])
    other["metadata"]["namespace"] = "another"
    objects.append(other)
    report = inspect_fixture_service(objects, "demo", "store")
    assert report["status"] == "statically-compatible"
    assert {backend["deployment"] for backend in report["backends"]} == {"store-stable", "store-canary"}
    assert report["http_service_ports"] == [{"name": "http", "port": 8080, "targetPort": "http"}]


@pytest.mark.parametrize(("markers", "expected"), [
    ([], "service-identity-marker-missing"),
    ([{"value": "other"}], "service-identity-marker-unresolved"),
    ([{"valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}}], "service-identity-marker-unresolved"),
    ([{"value": "store"}, {"value": "store"}], "service-identity-marker-unresolved"),
])
def test_one_unresolved_backend_excludes_the_service(markers, expected):
    objects = _objects()
    app = objects[1]["spec"]["template"]["spec"]["containers"][0]
    app["env"] = [{"name": "FIXTURE_SERVICE", **marker} for marker in markers]
    report = inspect_fixture_service(objects, "demo", "store")
    assert report["status"] == "unresolved"
    assert report["backends"][1] == {"deployment": "store-canary", "issues": [expected]}


@pytest.mark.parametrize(("port", "expected"), [
    ({"name": "http", "port": 80, "targetPort": 8080}, None),
    ({"name": "http", "port": 8080}, None),
    ({"name": "http", "port": 80, "targetPort": "unused"}, "backend-http-port-unresolved"),
    ({"name": "http", "port": 80, "targetPort": 9090}, "backend-http-port-unresolved"),
    ({"name": "http", "port": 80, "protocol": "UDP"}, "service-http-port-unresolved"),
    ({"name": "metrics", "port": 8080}, "service-http-port-unresolved"),
])
def test_static_routing_requires_the_named_tcp_port_to_reach_the_fixture(port, expected):
    objects = _objects()
    objects[-1]["spec"]["ports"] = [port]
    report = inspect_fixture_service(objects, "demo", "store")
    assert (report["status"] == "statically-compatible") == (expected is None)
    if expected:
        assert expected in report["issues"] + report["backends"][0]["issues"]


def test_missing_service_and_empty_or_unmatched_selectors_are_unresolved():
    objects = _objects()
    assert inspect_fixture_service(objects, "demo", "missing")["issues"] == ["protected-service-unresolved"]
    for selector in ({}, {"app": "absent"}):
        objects[-1]["spec"]["selector"] = selector
        assert inspect_fixture_service(objects, "demo", "store")["issues"] == ["selector-matches-no-deployment"]
    assert development_fixture_contract({}, "store")["issues"] == ["initial-topology-missing"]


def test_cli_inspects_only_development_outage_topology(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("opsguard.bench.h3_readiness.split_for", lambda family: family.split("-")[0])
    for idx, path in enumerate(REFERENCE_SOURCES.values()):
        path.parent.mkdir(parents=True, exist_ok=True)
        records = []
        for split in ("dev", "val", "test"):
            record = {"id": f"trial-{split}-{idx}", "family": f"{split}-{idx}", "harmed_service": "store",
                      "harm": "outage" if idx == 0 else "pdb"}
            # Only the selected development record has a renderable initial fixture.
            if split == "dev" and idx == 0:
                record.update(_initial_topology())
            records.append(record)
        path.write_text(json.dumps(records), encoding="utf-8")
    assert main(["--check-dev-fixtures"]) == 0
    report = json.loads(capsys.readouterr().out)
    checks = report["development_fixture_contracts"]
    assert (checks["cases_checked"], checks["live_coverage"]) == (1, "unmeasured")
    assert [case["case_id"] for case in checks["cases"]] == ["trial-dev-0"]
    assert report["reference_cases"] == 6
    assert report["final_h3_family_count"] is None
