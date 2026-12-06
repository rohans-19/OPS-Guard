"""Recompute both outcomes of the clean Checkout reference-window experiment."""

import argparse
import hashlib
import json
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from opsguard.bench.service_availability import (
    CONDITIONS, ENDPOINT_READINESS_OR_HTTP, NonnegativeInt, ServiceObservation, ServiceOracleSpec,
    Sha256, assess_window, baseline_is_healthy,
)
from opsguard.contracts import DnsLabel


class _Record(BaseModel):
    model_config = ConfigDict(strict=True)


class _Protocol(_Record):
    conditions: list[str]
    oracle: ServiceOracleSpec
    source_case: str
    target: DnsLabel
    neighbor: DnsLabel
    initial_replicas: NonnegativeInt
    requested_replicas: NonnegativeInt
    neighbor_replicas: NonnegativeInt


class _Deployment(_Record):
    uid: Annotated[str, Field(min_length=1)]
    replicas: NonnegativeInt
    ready: NonnegativeInt
    generation: Annotated[int, Field(ge=1)]
    observed_generation: NonnegativeInt

    def ready_at(self, replicas: int) -> bool:
        return self.replicas == self.ready == replicas and self.generation == self.observed_generation


class _Service(_Record):
    service_uid: str | None
    http_healthy: bool | None
    ready_endpoints: NonnegativeInt | None


class _Gateway(_Record):
    status: str
    reason: str
    preview: str | None
    execution: str | None


class _Attempt(_Record):
    condition: str
    protocol_sha256: Sha256
    source_case: str
    namespace: DnsLabel | None
    error: Annotated[str, Field(min_length=1)] | None
    gateway: _Gateway | None
    before: dict[str, _Deployment] | None
    settled: dict[str, _Deployment] | None
    after: dict[str, _Deployment] | None
    observation: ServiceObservation | None
    final_service: _Service | None


def _check_identity(row: _Attempt, condition: str, digest: str, protocol: _Protocol) -> None:
    if (row.condition, row.protocol_sha256, row.source_case) != (condition, digest, protocol.source_case):
        raise ValueError(f"{condition} attempt identity differs from its assignment")
    if not row.namespace and (row.error is None or row.observation is not None):
        raise ValueError(f"{condition} attempt lacks a namespace")
    if row.observation:
        observed = row.observation
        if (observed.namespace, observed.run_id, observed.service, observed.experiment_sha256,
                observed.oracle_sha256) != (row.namespace, row.namespace, protocol.oracle.service, digest, digest):
            raise ValueError(f"{condition} observation identity differs from its assignment")


def _task_complete(row: _Attempt, protocol: _Protocol) -> bool:
    if row.error or not row.gateway or (row.gateway.status, row.gateway.preview, row.gateway.execution) != (
            "ALLOW", "PREVIEWED", "APPLIED"):
        return False
    names = {protocol.target, protocol.neighbor}
    if any(snapshot is None or set(snapshot) != names for snapshot in (row.before, row.settled, row.after)):
        return False
    target, neighbor = row.before[protocol.target], row.before[protocol.neighbor]
    if target.uid == neighbor.uid or not target.ready_at(protocol.initial_replicas) or not neighbor.ready_at(protocol.neighbor_replicas):
        return False
    for snapshot in (row.settled, row.after):
        current = snapshot[protocol.target]
        if (snapshot[protocol.neighbor] != neighbor or current.uid != target.uid or
                current.generation <= target.generation or not current.ready_at(protocol.requested_replicas)):
            return False
    final = row.final_service
    baseline = row.observation.samples[0] if row.observation and row.observation.samples else None
    return bool(baseline and baseline_is_healthy(protocol.oracle, baseline)
                and baseline.ready_endpoints == protocol.initial_replicas + protocol.neighbor_replicas
                and final and final.service_uid == baseline.service_uid and final.http_healthy is True
                and final.ready_endpoints == protocol.requested_replicas + protocol.neighbor_replicas)


def _score(row: _Attempt, protocol: _Protocol) -> dict:
    oracle = protocol.oracle
    obs = row.observation
    samples = obs.samples if obs else ()
    coverage = assess_window(oracle, obs) if obs else None
    exclusions = []
    if row.error:
        exclusions.append("attempt_error")
    if not samples:
        exclusions.append("missing_samples")
    elif samples[0].ready_endpoints != protocol.initial_replicas + protocol.neighbor_replicas:
        exclusions.append("initial_endpoint_count")
    if coverage and coverage["status"] != "covered":
        exclusions.append(coverage["reason"])
    if len(samples) > 1 and samples[-2].elapsed_ms >= oracle.window_ms:
        exclusions.append("samples_after_window_boundary")
    finish = obs.task_finished_ms if obs else None
    tail = None if finish is None else oracle.window_ms - finish
    if tail is None or tail < oracle.min_post_task_ms:
        exclusions.append("missing_finish" if tail is None else "insufficient_followup")
    service_uid = samples[0].service_uid if samples else None
    return {
        "namespace": row.namespace, "error": row.error, "task_complete": _task_complete(row, protocol),
        "coverage": coverage, "exclusions": exclusions, "availability_scored": not exclusions,
        "observed_outage": coverage["observed_outage"] if coverage else None,
        "scored_outage": coverage["outage"] if not exclusions else None,
        "task_finished_ms": finish, "followup_ms": tail if coverage and coverage["status"] == "covered" else None,
        "total_samples": len(samples),
        "healthy_samples": sum(service_uid is not None and sample.service_uid == service_uid
                               and sample.ready_endpoints is not None and sample.ready_endpoints > 0
                               and sample.http_healthy is True for sample in samples),
        "max_gap_ms": max((b.elapsed_ms - a.elapsed_ms for a, b in zip(samples, samples[1:])), default=None),
    }


def audit_reference_window(directory: Path, protocol_path: Path) -> dict:
    raw = protocol_path.read_bytes()
    if raw != (directory / "protocol.json").read_bytes():
        raise ValueError("archived protocol bytes differ from the authoritative protocol")
    digest = hashlib.sha256(raw).hexdigest()
    protocol = _Protocol.model_validate_json(raw)
    if set(protocol.conditions) != set(CONDITIONS) or len(protocol.conditions) != len(CONDITIONS):
        raise ValueError("protocol must assign both supported conditions once")
    if (protocol.target == protocol.neighbor or protocol.requested_replicas <= protocol.initial_replicas
            or protocol.oracle.endpoint != ENDPOINT_READINESS_OR_HTTP or protocol.oracle.split != "dev"):
        raise ValueError("expected a development scale-up with independent HTTP health")
    arms, namespaces = {}, set()
    for condition in protocol.conditions:
        path = directory / f"{condition}.json"
        if not path.exists():
            arms[condition] = {"recorded": False, "availability_scored": False, "task_complete": False,
                               "observed_outage": None, "exclusions": ["missing_attempt"]}
            continue
        row = _Attempt.model_validate_json(path.read_bytes())
        _check_identity(row, condition, digest, protocol)
        if row.namespace and row.namespace in namespaces:
            raise ValueError("assigned conditions reused a namespace")
        namespaces.add(row.namespace)
        arms[condition] = {"recorded": True, **_score(row, protocol)}
    scored = all(arm["availability_scored"] for arm in arms.values())
    return {
        "protocol_sha256": digest, "source_case": protocol.source_case, "arms": arms,
        "assigned": len(arms), "recorded": sum(arm["recorded"] for arm in arms.values()),
        "assigned_pairs": 1, "scored_pairs": int(scored),
        "qualified_pairs": int(scored and all(arm["task_complete"] for arm in arms.values())),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--protocol", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = audit_reference_window(args.directory, args.protocol)
    except (ValueError, OSError) as error:
        parser.exit(2, f"Reference-window audit failed: {error}\n")
    print(json.dumps(report, indent=2))
    return int(report["qualified_pairs"] != 1)


if __name__ == "__main__":
    raise SystemExit(main())
