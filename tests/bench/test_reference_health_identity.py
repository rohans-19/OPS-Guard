from opsguard.bench.impact_tasks import fixture_objects


def test_reference_health_identity_comes_from_each_workload_declaration():
    topology = {
        "services": {"store": {"app": "store"}},
        "deployments": {
            "stable": {"replicas": 1, "labels": {"app": "store"}, "fixture_service": "store"},
            "canary": {"replicas": 1, "labels": {"app": "store"}, "fixture_service": "store"},
            "legacy": {"replicas": 1, "labels": {"app": "store"}},
        },
        "configmaps": {},
        "pdbs": {},
    }
    objects = fixture_objects(topology, namespace="demo")
    identities = {}
    for workload in objects:
        if workload["kind"] == "Deployment":
            env = workload["spec"]["template"]["spec"]["containers"][0]["env"]
            identities[workload["metadata"]["name"]] = [
                entry["value"] for entry in env if entry["name"] == "FIXTURE_SERVICE"
            ]
    assert identities == {"stable": ["store"], "canary": ["store"], "legacy": []}
