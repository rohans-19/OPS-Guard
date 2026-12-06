import asyncio
import json
from pathlib import Path

import pytest

from opsguard.bench import reference_window
from opsguard.bench.reference_window_audit import audit_reference_window


ROOT = Path(__file__).resolve().parents[2]


def test_settlement_waits_for_the_named_service_and_original_canary(monkeypatch):
    plan = json.loads((ROOT / reference_window.PROTOCOL).read_bytes())
    api, canary = plan["target"], plan["neighbor"]
    initial = {"uid": "api-uid", "generation": 1, "observed_generation": 1, "ready": 3, "replicas": 3}
    before = {api: initial, canary: dict(initial, uid="canary-uid", ready=2, replicas=2)}
    final = {api: dict(initial, generation=2, observed_generation=2, ready=4, replicas=4), canary: before[canary]}
    snapshots = iter([final, {**final, canary: dict(before[canary], uid="another")}, final])
    responses = iter(["wrong-service", "checkout-uid", "checkout-uid"])

    async def read_states(*args):
        return next(snapshots)

    async def read_service(*args):
        return {"service_uid": next(responses), "ready_endpoints": 6, "http_healthy": True}

    monkeypatch.setattr(reference_window, "_states", read_states)
    monkeypatch.setattr(reference_window, "_service", read_service)
    result = asyncio.run(reference_window._settled_states(None, None, None, before, plan, "checkout-uid"))
    assert result == final and next(responses, None) is None


def test_capture_keeps_both_assignments_after_fixture_failure(tmp_path, monkeypatch):
    conditions = []

    async def failed_setup(root, cluster, plan, digest, condition, row):
        conditions.append(condition)
        raise RuntimeError("fixture setup unavailable")

    monkeypatch.setattr(reference_window, "_capture", failed_setup)
    directory = tmp_path / "capture"
    assert asyncio.run(reference_window.run(ROOT, "unused", directory)) == 1
    protocol = ROOT / reference_window.PROTOCOL
    assert conditions == json.loads(protocol.read_bytes())["conditions"]
    assert (directory / "protocol.json").read_bytes() == protocol.read_bytes()
    audit = audit_reference_window(directory, protocol)
    assert (audit["assigned"], audit["recorded"], audit["scored_pairs"]) == (2, 2, 0)
    for arm in audit["arms"].values():
        assert "fixture setup unavailable" in arm["error"]
    with pytest.raises(FileExistsError):
        asyncio.run(reference_window.run(ROOT, "unused", directory))
