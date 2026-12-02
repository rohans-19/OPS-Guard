import json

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
