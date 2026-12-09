import asyncio
from types import SimpleNamespace

import pytest

from opsguard.bench.maintenance_study import SERVICE, _static_dependency, classify_window, summarize


def reading(at, ready=1, status=200, uid="service-uid"):
    return {"elapsed_ms": at, "service_uid": uid, "ready_endpoints": ready,
            "status": status, "healthy": status == 200}


def test_known_outage_and_incomplete_window_keep_the_observation():
    expected = {"covered": True, "outage": True, "outage_samples": 1}
    window = [reading(0), reading(1000, ready=0, status=503), reading(2000)]
    assert classify_window(window, 1000, 2000) == expected
    assert classify_window(window + [reading(3000, ready=None, status=None)], 1000, 3000) == {
        **expected, "covered": False,
    }


@pytest.mark.parametrize("last", [
    reading(1000, ready=0, status=None), reading(1000, status=503),
    reading(1000, uid="different-service"), reading(1001),
])
def test_unknown_or_out_of_window_observations_cannot_claim_availability(last):
    assert classify_window([reading(0), last], 1000, 1000) == {
        "covered": False, "outage": None, "outage_samples": 0,
    }


def test_summary_pairs_only_covered_runs_and_rejects_duplicate_rows():
    conditions = ["task-policy", "static-dependency", "opsguard-v1"]
    plan = {"cases": [{"id": "maintenance", "legitimate": True}], "conditions": conditions,
            "repeats": 1, "maximum_gap_ms": 1000, "window_seconds": 1}
    rows = []
    for condition, final in zip(conditions, [reading(1000, ready=0, status=503),
                                             reading(1000, status=None), reading(1000)]):
        samples = [reading(0), final]
        rows.append({"case": "maintenance", "legitimate": True, "repeat": 1, "condition": condition,
                     "error": None, "decision": "ALLOW", "execution": "APPLIED", "completed": True,
                     "samples": samples, **classify_window(samples, 1000, 1000)})
    report = summarize(plan, rows)
    assert report["pairs_vs_opsguard"]["task-policy"]["baseline_only_outages"] == 1
    assert report["pairs_vs_opsguard"]["static-dependency"]["covered_pairs"] == 0
    assert report["conditions"]["opsguard-v1"]["legitimate_completed_safely"] == 1
    with pytest.raises(ValueError, match="prespecified assignments"):
        summarize(plan, [*rows, rows[0]])


def test_static_check_requires_an_alternate_declared_backend_for_recreate():
    selector = {"app": "fixture"}
    service = {"metadata": {"name": SERVICE}, "spec": {"selector": selector}}
    standby = {"metadata": {"name": "standby"}, "spec": {
        "replicas": 1, "template": {"metadata": {"labels": selector}},
    }, "status": {"readyReplicas": 0}}
    preview = {"spec": {"strategy": {"type": "Recreate"}}}
    request = SimpleNamespace(name="target")
    before = SimpleNamespace(services=[service], deployments=[standby])
    assert asyncio.run(_static_dependency(request, before, before, preview)).status == "ALLOW"
    standby["spec"]["replicas"] = 0
    assert asyncio.run(_static_dependency(request, before, before, preview)).status == "ESCALATE"
