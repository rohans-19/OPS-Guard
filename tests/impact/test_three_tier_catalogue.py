import json
from copy import deepcopy

from opsguard.impact.state import ClusterState
from opsguard.impact.validate import change_objects, get_fixture, kubectl_args


def test_three_tier_changes_have_distinct_safe_effects():
    fixture = get_fixture("three-tier")
    namespace = "effects-test"
    state = ClusterState.from_objects(namespace, fixture.manifest(namespace, "unused"))
    changes = {change.id: change for change in fixture.catalogue}
    assert len(changes) == len(fixture.catalogue)
    assert not any(change.harmful for change in changes.values())

    change = changes["checkout-api-scale-up"]
    before, after = change_objects(change, state)
    assert before["spec"]["replicas"] == 1
    assert after["spec"] == {**before["spec"], "replicas": 2}
    assert any(call.caller == "frontend" for call in fixture.topology.callers_of("checkout-api"))
    assert json.loads(kubectl_args(change, namespace, state)[-1]) == {"spec": {"replicas": 2}}

    change = changes["checkout-api-activate"]
    before, after = change_objects(change, state)
    assert before["data"]["mode"] == "enabled"
    assert after["data"] == {**before["data"], "mode": "active"}
    setting, = fixture.topology.settings_for("checkout-settings", "mode")
    assert setting.consumer == "checkout-api"
    assert setting.reload == "live"
    assert {before["data"]["mode"], after["data"]["mode"]} <= setting.healthy
    assert json.loads(kubectl_args(change, namespace, state)[-1]) == {"data": {"mode": "active"}}


def test_frontend_restart_changes_only_the_pod_template_marker():
    fixture = get_fixture("three-tier")
    namespace = "effects-test"
    state = ClusterState.from_objects(namespace, fixture.manifest(namespace, "unused"))
    change, = (case for case in fixture.catalogue if case.id == "frontend-restart")
    before, after = change_objects(change, state)
    assert change.verb == "restart" and change.kind == "Deployment" and change.name == "frontend"
    expected = deepcopy(before)
    marker = {"kubectl.kubernetes.io/restartedAt": "2026-12-06T00:00:00Z"}
    expected["spec"]["template"]["metadata"].setdefault("annotations", {}).update(marker)
    assert after == expected and after != before
    command = kubectl_args(change, namespace, state)
    assert command[:-1] == ["-n", namespace, "patch", "deployment/frontend", "--type", "strategic", "-p"]
    assert json.loads(command[-1]) == {"spec": {"template": {"metadata": {"annotations": marker}}}}
