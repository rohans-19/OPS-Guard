from copy import deepcopy
from hashlib import sha256

import pytest
import yaml

from opsguard.bench.boutique_maintenance import ROLE, STANDBY, TARGET, configure_boutique, select_upstream_target


def frontend_objects():
    selector = {"app": "frontend"}
    return [
        {"kind": "Service", "metadata": {"name": "frontend-external"}, "spec": {
            "type": "LoadBalancer", "selector": selector,
        }},
        {"kind": "Deployment", "metadata": {"name": "frontend"}, "spec": {
            "replicas": 1, "selector": {"matchLabels": selector},
            "template": {"metadata": {"labels": selector}, "spec": {
                "containers": [{"readinessProbe": {"httpGet": {"port": 8080, "path": "/_healthz"}}}],
            }},
        }},
    ]


def test_selects_upstream_frontend_by_the_unique_public_selector():
    raw = yaml.safe_dump_all(frontend_objects()).encode()
    lock = {"manifest_sha256": sha256(raw).hexdigest()}
    assert select_upstream_target(raw, lock) == ("frontend-external", "frontend")
    with pytest.raises(ValueError, match="differs from the pinned"):
        select_upstream_target(raw + b"\n", lock)


def test_namespaced_replica_selectors_share_traffic_without_overlapping_controller_ownership():
    original = frontend_objects()
    preserved = deepcopy(original)
    configured = configure_boutique(original, {"strategy": "RollingUpdate", "standby_ready": False})
    assert original == preserved
    svc = configured[0]
    assert svc["spec"]["selector"] == {"app": "frontend"}
    by_name = {d["metadata"]["name"]: d["spec"] for d in configured[1:]}
    assert by_name[TARGET]["selector"]["matchLabels"] == {"app": "frontend", ROLE: "primary"}
    assert by_name[STANDBY]["selector"]["matchLabels"] == {"app": "frontend", ROLE: "standby"}
    assert by_name[TARGET]["strategy"]["rollingUpdate"] == {"maxSurge": 1, "maxUnavailable": 0}
    probe = by_name[STANDBY]["template"]["spec"]["containers"][0]["readinessProbe"]
    assert probe == {"tcpSocket": {"port": 1}}
