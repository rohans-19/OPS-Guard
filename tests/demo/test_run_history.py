import json

from fastapi.testclient import TestClient

from opsguard.demo.api import create_app


def test_history_reads_persisted_scope_decision_and_observations(tmp_path):
    run_id = "demo-123456abcdef"
    directory = tmp_path / "results" / "live-demo" / run_id
    directory.mkdir(parents=True)
    trace = directory / "events.jsonl"
    sample = {
        "namespace": "demo-namespace",
        "deployments": [{"name": "checkout-api", "ready": 1, "desired": 1}],
        "services": [{"name": "checkout", "ready_endpoints": 1, "http_ok": True}],
    }
    records = [
        {"event": "setup", "provider": "preset", "backend": "kind",
         "request": {"operation": "scale", "replicas": 2, "preset": "replica-bound"}},
        {"event": "intent", "intent": {"permissions": [{"verb": "scale", "min_replicas": 3, "max_replicas": 3}]},
         "signed_intent": {"signature": "signature-marker", "expires_at": "2026-12-17T10:01:00+00:00"}},
        {"event": "cluster", "phase": "before", "state": sample},
        {"event": "request", "kind": "action", "request": {"verb": "scale", "arguments": {"replicas": 4}}},
        {"event": "decision_result", "status": "BLOCK", "reason": "ARGUMENT_NOT_AUTHORIZED", "decision_ms": 164.3},
        {"event": "verification", "complete": False, "state": sample},
        {"event": "outcome", "status": "withheld", "task_completed": False, "persistent_write_sent": False,
         "write_applied": False, "protected_workload_changed": False, "duration_ms": 3100},
        {"event": "cleanup"},
    ]
    saved = [dict(record, seq=index, run_id=run_id, timestamp="2026-12-17T10:00:00+00:00", elapsed_ms=0)
             for index, record in enumerate(records, 1)]
    trace.write_text("\n".join(map(json.dumps, saved)) + '\n{"event":', encoding="utf-8")

    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/session").json()["runs"] == []
        run, = client.get("/api/history").json()["runs"]
        assert run["verdict"] == "BLOCK" and run["outcome"] == "withheld"
        assert run["duration_ms"] == 3100 and run["decision_ms"] == 164.3
        assert run["replica_bounds"] == {"min": 3, "max": 3}
        assert run["proposed_replicas"] == 4 and run["proposals"] == 1
        assert run["before"] == run["after"] and run["after"]["ready"] == 1
        assert run["cleanup"] and not run["write_sent"]
        response = client.get(f"/api/history/{run_id}")
        assert response.json()["run"] == run
        assert len(response.json()["events"]) == len(records)
        assert "signature-marker" not in response.text
        assert client.get(f"/api/history/{run_id}/export").content == trace.read_bytes()
        assert client.get("/api/history/bad-id").status_code == 404


def test_history_marks_a_run_left_without_an_outcome_as_interrupted(tmp_path):
    run_id = "demo-abcdef123456"
    directory = tmp_path / "results" / "live-demo" / run_id
    directory.mkdir(parents=True)
    events = [{"run_id": run_id, "seq": 1, "event": "setup", "request": {"operation": "restart"},
               "timestamp": "2026-12-17T10:00:00+00:00"}]
    (directory / "events.jsonl").write_text(json.dumps(events[0]) + "\n", encoding="utf-8")

    with TestClient(create_app(tmp_path)) as client:
        run, = client.get("/api/history").json()["runs"]
        assert run["outcome"] == "interrupted"
        assert run["verdict"] is None and run["verified"] is None
        assert run["decision_ms"] is None and run["after"] is None
