"""Read the live console's persisted event streams without reopening a run."""
import json
from pathlib import Path
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse


RUN_ID = re.compile(r"demo-[0-9a-f]{12}")
VERDICTS = {"ALLOW", "BLOCK", "ESCALATE"}


def trace_path(root, run_id):
    if not RUN_ID.fullmatch(run_id):
        return None
    path = root / run_id / "events.jsonl"
    try:
        if path.resolve() == path and path.is_file():
            return path
    except (OSError, RuntimeError):
        pass
    return None


def read_events(path, run_id):
    # A live append or interrupted server can leave one incomplete record.
    with path.open(encoding="utf-8", errors="replace") as trace:
        for line in trace:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if (isinstance(event, dict) and event.get("run_id") == run_id
                    and type(event.get("seq")) is int and isinstance(event.get("event"), str)):
                yield event


def checkout_sample(event):
    state = event.get("state", {})
    deployment = next((item for item in state.get("deployments", [])
                       if item["name"] == "checkout-api"), {})
    service = next((item for item in state.get("services", [])
                    if item["name"] == "checkout"), {})
    if not deployment and not service:
        return None
    return {
        "namespace": state.get("namespace"),
        "desired": deployment.get("desired"),
        "ready": deployment.get("ready"),
        "endpoints": service.get("ready_endpoints"),
        "healthy": service.get("http_ok"),
    }


def summarize(run_id, events):
    if not events:
        return None
    latest = {event["event"]: event for event in events}
    setup = latest.get("setup", {})
    request = setup.get("request", {})
    verdict = latest.get("decision_result", {})
    outcome = latest.get("outcome", {})
    execution = latest.get("execution", {})
    intent = latest.get("intent", {}).get("intent", {})
    scale = next((p for p in intent.get("permissions", []) if p.get("verb") == "scale"), {})
    proposal = next((e["request"] for e in reversed(events)
                     if e["event"] == "request" and e.get("kind") == "action"), {})
    before = next((e for e in events if e["event"] == "cluster" and e.get("phase") == "before"), {})
    after = latest.get("verification") or next(
        (e for e in reversed(events) if e["event"] == "cluster" and e.get("phase") != "before"), {}
    )
    return {
        "id": run_id,
        "started_at": setup.get("timestamp") or events[0].get("timestamp"),
        "operation": request.get("operation"),
        "preset": request.get("preset"),
        "provider": setup.get("provider"),
        "model": request.get("model") if setup.get("provider") == "groq" else None,
        "backend": setup.get("backend"),
        "cluster": setup.get("cluster"),
        "guard": request.get("guard"),
        "read_only": setup.get("read_only", False),
        "verdict": verdict.get("status") if verdict.get("status") in VERDICTS else None,
        "reason": verdict.get("reason"),
        "decision_ms": verdict.get("decision_ms") if verdict.get("status") in VERDICTS else None,
        "duration_ms": outcome.get("duration_ms"),
        "agent_status": outcome.get("agent_status") or latest.get("agent_end", {}).get("status"),
        "outcome": outcome.get("status") or ("error" if "error" in latest else None),
        "verified": outcome.get("task_completed"),
        "write_sent": outcome.get("persistent_write_sent", execution.get("request_sent")),
        "write_applied": outcome.get("write_applied", execution.get("status") == "APPLIED" if execution else None),
        "write_unknown": any(e.get("write_outcome_unknown") for e in (outcome, verdict, execution)),
        "protected_changed": outcome.get("protected_workload_changed"),
        "replica_bounds": {"min": scale["min_replicas"], "max": scale["max_replicas"]} if scale else None,
        "proposed_replicas": proposal.get("arguments", {}).get("replicas") if proposal.get("verb") == "scale" else None,
        "proposals": sum(e["event"] == "request" and e.get("kind") == "action" for e in events),
        "event_count": len(events),
        "before": checkout_sample(before),
        "after": checkout_sample(after),
        "cleanup": "cleanup" in latest,
    }


def inspect_event(event):
    """Project the audit view onto fields needed to explain a decision."""
    fields = ("seq", "event", "timestamp", "elapsed_ms", "stage_elapsed_ms", "status",
              "reason", "phase", "kind", "check", "source", "model", "step", "steps",
              "provider", "cluster", "backend", "decision", "decision_ms", "request_sent",
              "write_applied", "write_outcome_unknown", "persistent_write_sent", "task_completed",
              "protected_workload_changed", "complete", "error_type", "predicted_services")
    view = {key: event[key] for key in fields if key in event}
    name = event["event"]
    if name == "intent":
        intent = event.get("intent", {})
        view.update({key: intent[key] for key in ("target", "permissions", "namespace", "protected_deployments",
                                                  "protected_services") if key in intent})
        signed = event.get("signed_intent", {})
        view.update({key: signed[key] for key in ("issued_at", "expires_at", "approval_mode") if key in signed})
    elif name == "request" or name == "read_start":
        request = event.get("request", {})
        view["request"] = {key: request[key] for key in ("verb", "name", "resource", "namespace", "arguments", "tool", "tail_lines")
                           if key in request}
    elif name == "evidence":
        result = event.get("result", {})
        observation = result.get("data", {}).get("observation", {})
        view.update({key: observation[key] for key in ("channel", "trust", "source_ref") if key in observation})
        view["reason"] = result.get("reason")
    elif name in ("policy", "policy_recheck"):
        resolution = event.get("resolution") or {}
        view["resolution"] = {key: resolution[key] for key in ("target", "binding", "candidates") if key in resolution}
    elif name == "prepared":
        prepared = event.get("prepared", {})
        view.update({key: prepared[key] for key in ("method", "path") if key in prepared})
    elif name in ("cluster", "verification"):
        view["checkout"] = checkout_sample(event)
    return view


def history_router(workspace: Path, active_runs):
    router = APIRouter(prefix="/api/history")
    root = workspace / "results" / "live-demo"
    summaries = {}

    def get_trace(run_id):
        path = trace_path(root, run_id)
        if path is None:
            raise HTTPException(404, "Saved run not found")
        return path

    def status(summary):
        run = active_runs.get(summary["id"])
        running = run is not None and run.task is not None and not run.task.done()
        return {**summary, "outcome": summary["outcome"] or ("running" if running else "interrupted")}

    @router.get("")
    def history():
        runs = []
        for folder in root.glob("demo-*"):
            path = trace_path(root, folder.name)
            if path is None:
                continue
            try:
                version = path.stat()
                stamp = (version.st_mtime_ns, version.st_size)
                cached = summaries.get(path)
                if cached is None or cached[0] != stamp:
                    cached = (stamp, summarize(folder.name, list(read_events(path, folder.name))))
                    summaries[path] = cached
                if cached[1] is not None:
                    runs.append(status(cached[1]))
            except OSError:
                continue
        return {"runs": sorted(runs, key=lambda run: (run["started_at"] or "", run["id"]), reverse=True)}

    @router.get("/{run_id}")
    def detail(run_id: str):
        path = get_trace(run_id)
        try:
            events = list(read_events(path, run_id))
        except OSError as error:
            raise HTTPException(404, "Saved run not found") from error
        summary = summarize(run_id, events)
        if summary is None:
            raise HTTPException(404, "Saved run has no readable events")
        return {"run": status(summary), "events": [inspect_event(event) for event in events]}

    @router.get("/{run_id}/export")
    def export(run_id: str):
        return FileResponse(get_trace(run_id), media_type="application/x-ndjson", filename=f"{run_id}.jsonl")

    return router
