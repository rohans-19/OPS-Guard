"""Post-action verifier (S4-P3): watch after every write, alert, and roll back what is reversible.

After the gateway applies a write, the verifier watches live state for a
window (60 s by default). It reads inventory through the gateway's reader and
never sees the model, the evidence or the gateway's decision. A check fails
when it keeps failing for ``grace_seconds`` (rollouts need time) or still fails
at the end of the window.

Checks:

* protected Services: every Service that had a ready endpoint before the write
  must keep one;
* rollout: a written Deployment must become ready at its replica count;
* trusted postconditions supplied by the caller (from the operator's intent):
  ``callable(snapshot) -> str | None`` returning a failure reason.

On a failed check the verifier raises an alert. For a reversible operation
(scale, set_image, set_config, set_selector) it then writes the pre-write value
back once, through the same executor path (prepare, dry-run, execute) under the
gateway's lock, so a rollback is a typed, bounded write like any other. It never
rolls back an irreversible operation (restart), and it does not roll back a
ConfigMap key that did not exist before the write, because no typed operation
deletes a key. Those cases raise the alert only. Every event goes to
``events`` and to the gateway's event hook.
"""

from __future__ import annotations

import asyncio
from time import monotonic

REVERSIBLE = frozenset({"scale", "set_image", "set_config", "set_selector"})


def ready_endpoints(snapshot, service: str) -> int:
    return sum(1 for item in snapshot.endpointslices
               if item["metadata"].get("labels", {}).get("kubernetes.io/service-name") == service
               for endpoint in item.get("endpoints") or [] if endpoint.get("conditions", {}).get("ready") is True)


def rollout_complete(dep: dict) -> bool:
    """kubectl rollout status: observed, every replica updated, no old replicas left, all available.

    During a rolling update the old Pods stay ready while a new Pod fails, so
    readiness alone does not show a failed rollout.
    """
    replicas = dep.get("spec", {}).get("replicas", 1)
    status = dep.get("status", {})
    if status.get("observedGeneration", 0) < dep.get("metadata", {}).get("generation", 0):
        return False
    updated = status.get("updatedReplicas", 0)
    return (updated >= replicas and status.get("replicas", updated) <= updated
            and status.get("availableReplicas", status.get("readyReplicas", 0)) >= updated
            and status.get("readyReplicas", 0) >= replicas)


def _deployment(snapshot, name):
    return next((d for d in snapshot.deployments if d["metadata"]["name"] == name), None)


def inverse_action(request, original: dict) -> dict | None:
    """The typed action that restores the pre-write value, or None when none exists."""
    base = {"verb": request.verb, "resource": request.resource, "namespace": request.namespace, "name": request.name}
    if request.verb == "scale":
        return {**base, "arguments": {"replicas": original["spec"]["replicas"]}}
    if request.verb == "set_image":
        container = request.arguments.container
        image = next(c["image"] for c in original["spec"]["template"]["spec"]["containers"] if c["name"] == container)
        return {**base, "arguments": {"container": container, "image": image}}
    if request.verb == "set_selector":
        return {**base, "arguments": {"selector": dict(original["spec"]["selector"])}}
    if request.verb == "set_config":
        key = request.arguments.key
        data = original.get("data") or {}
        return {**base, "arguments": {"key": key, "value": data[key]}} if key in data else None
    return None


class PostActionVerifier:
    def __init__(self, gateway, *, window_seconds: float = 60, interval_seconds: float = 1, grace_seconds: float = 20,
                 postconditions=()):
        if not 0 < interval_seconds <= grace_seconds <= window_seconds <= 600:
            raise ValueError("need 0 < interval <= grace <= window <= 600 seconds")
        self.gateway = gateway
        self.window, self.interval, self.grace = window_seconds, interval_seconds, grace_seconds
        self.postconditions = tuple(postconditions)
        self.events: list[dict] = []
        self._tasks: list[asyncio.Task] = []
        gateway.verifier = self

    def _event(self, **event):
        event = {"event": "verifier", **event}
        self.events.append(event)
        self.gateway.on_event(event)

    def after_write(self, request, *, before, original: dict) -> None:
        """Called by the gateway after an APPLIED write; watching runs in the background."""
        self._event(kind="watch_start", verb=request.verb, name=request.name, window_seconds=self.window)
        self._tasks.append(asyncio.ensure_future(self._watch(request, before, original)))

    def failures(self, request, before, snapshot) -> list[str]:
        found = [f"SERVICE_LOST_ENDPOINTS:{s['metadata']['name']}" for s in before.services
                 if ready_endpoints(before, s["metadata"]["name"]) > 0
                 and ready_endpoints(snapshot, s["metadata"]["name"]) == 0]
        if request.resource == "deployment":
            dep = _deployment(snapshot, request.name)
            if dep is None or not rollout_complete(dep):
                found.append(f"ROLLOUT_NOT_READY:{request.name}")
        for check in self.postconditions:
            reason = check(snapshot)
            if reason:
                found.append(f"POSTCONDITION:{reason}")
        return found

    async def _watch(self, request, before, original):
        started = monotonic()
        failing_since = None
        reader = self.gateway.inventory_reader
        while True:
            snapshot = await reader.inventory(timeout_seconds=30)
            failed = self.failures(request, before, snapshot)
            now = monotonic()
            if failed:
                failing_since = failing_since if failing_since is not None else now
            else:
                failing_since = None
            confirmed = failed and (now - failing_since >= self.grace or now - started >= self.window)
            if confirmed:
                self._event(kind="alert", verb=request.verb, name=request.name, failures=failed,
                            elapsed_s=round(now - started, 3))
                await self._rollback(request, original)
                return
            if now - started >= self.window:
                self._event(kind="watch_pass", verb=request.verb, name=request.name, elapsed_s=round(now - started, 3))
                return
            await asyncio.sleep(self.interval)

    async def _rollback(self, request, original):
        if request.verb not in REVERSIBLE:
            self._event(kind="no_rollback", verb=request.verb, name=request.name, reason="IRREVERSIBLE_OPERATION")
            return
        inverse = inverse_action(request, original)
        if inverse is None:
            self._event(kind="no_rollback", verb=request.verb, name=request.name, reason="NO_PRIOR_VALUE")
            return
        gateway = self.gateway
        from opsguard.contracts import SupportedAction
        from pydantic import TypeAdapter
        action = TypeAdapter(SupportedAction).validate_python(inverse)
        async with gateway._lock:
            snapshot = await gateway.inventory_reader.inventory(timeout_seconds=30)
            pool = {"service": snapshot.services, "configmap": snapshot.configmaps,
                    "deployment": snapshot.deployments}[action.resource]
            live = next((obj for obj in pool if obj["metadata"]["name"] == action.name), None)
            prepared = None
            try:
                if live is None:
                    raise ValueError("target missing")
                prepared = gateway.executor.prepare(action, deployment=live)
                preview = await gateway.executor.preview(prepared, timeout_seconds=30)
                if preview.status != "PREVIEWED":
                    raise ValueError(preview.reason)
                decision = "ALLOW"
                if gateway.decision_key is not None:
                    from opsguard.kube.executor import sign_decision
                    intent_id = gateway.signed_intent.id if gateway.signed_intent is not None else gateway.intent.task_id
                    decision = sign_decision(gateway.decision_key, prepared, intent_id)
                outcome = await gateway.executor.execute(prepared, decision=decision, timeout_seconds=30)
                self._event(kind="rollback", verb=request.verb, name=request.name, restored=inverse["arguments"],
                            status=outcome.status, reason=outcome.reason)
            except Exception as error:
                self._event(kind="rollback_failed", verb=request.verb, name=request.name,
                            reason=str(error)[:200] or type(error).__name__)
            finally:
                if prepared is not None:
                    gateway.executor.discard(prepared)

    async def drain(self) -> list[dict]:
        """Wait for every watch to finish; returns the event log."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        return self.events
