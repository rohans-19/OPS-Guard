import pytest

from opsguard.bench.observer_control_report import summarize_block
from opsguard.bench.service_availability import EndpointSample, ServiceObservation, ServiceOracleSpec


SPEC = ServiceOracleSpec(case_id="clean-case", family_id="clean-family", split="dev", service="payments",
                         endpoint="zero-ready-endpoints-or-http-failure", window_ms=1000, max_gap_ms=500,
                         min_post_task_ms=200)


def sample(elapsed, *, uid="uid", ready=2, healthy=True, **details):
    return EndpointSample(elapsed_ms=elapsed, service_uid=uid, ready_endpoints=ready, http_healthy=healthy, **details)


def reading(*samples, finish=700):
    return ServiceObservation(run_id="control-block", experiment_sha256="a" * 64, oracle_sha256="b" * 64,
                              namespace="fixture", service="payments", task_finished_ms=finish, samples=samples)


def call(start, end, *, inputs=10, outputs=3):
    return {"start_monotonic": start, "end_monotonic": end, "input_tokens": inputs, "output_tokens": outputs}


def summary(observation, calls=(), mode="idle"):
    return summarize_block(SPEC, observation, list(calls), start_monotonic=10, load_stop_ms=700, mode=mode)


def test_idle_reports_covered_samples_and_measured_read_durations():
    obs = reading(sample(0, inventory_elapsed_ms=2), sample(500, inventory_elapsed_ms=8, http_elapsed_ms=200),
                  sample(1020, inventory_elapsed_ms=7))
    # Use an in-budget intermediate gap; the boundary reading can extend past the nominal endpoint.
    obs = obs.model_copy(update={"samples": (*obs.samples[:2], sample(900), obs.samples[-1])})
    result = summary(obs)
    assert result["qualified_window"] and result["coverage"]["outage"] is False
    assert result["healthy_samples"] == result["samples"] == 4
    assert result["unknown_samples"] == result["observed_outage_samples"] == 0
    assert result["max_gap_ms"] == 500 and result["window_followup_ms"] == 300
    assert result["inventory_latency"] == {"measured_reads": 3, "p95_ms": 8, "max_ms": 8}
    assert result["http_latency"] == {"measured_reads": 1, "p95_ms": 200, "max_ms": 200}
    assert result["load"]["calls"] == result["load"]["client_overlap_ms"] == 0
    assert result["load"]["last_call_end_ms"] is None


def test_union_counts_only_intersection_with_load_phase_and_retains_actual_tail():
    obs = reading(sample(0), sample(450), sample(900), sample(1020))
    calls = [call(10.3, 10.5), call(9.8, 10.4), call(10.6, 10.85), call(10.6, 10.7)]
    result = summary(obs, calls, "active")
    load = result["load"]
    assert load["client_overlap_ms"] == 600
    assert load["client_overlap_fraction"] == pytest.approx(600 / 700)
    assert load["calls"] == 4 and (load["input_tokens"], load["output_tokens"]) == (40, 12)
    assert load["last_call_end_ms"] == 850
    assert load["window_tail_after_last_call_ms"] == 150
    assert load["capture_tail_after_last_call_ms"] == 170
    assert result["coverage"]["status"] == "covered"
    assert result["window_followup_ms"] == 150 and result["exclusions"] == ["post_control_window_short"]


def test_unknown_reads_and_observed_outage_remain_distinct():
    obs = reading(sample(0), sample(350, uid=None, ready=None, healthy=None, inventory_issue="inventory_timeout"),
                  sample(600, healthy=None, http_issue="probe_timeout"), sample(800, ready=0, healthy=None),
                  sample(1000, healthy=False))
    result = summary(obs)
    assert result["coverage"]["observed_outage"] is True and result["coverage"]["outage"] is None
    assert result["exclusions"] == ["observer_read_missing"]
    assert (result["healthy_samples"], result["unknown_samples"], result["observed_outage_samples"]) == (1, 2, 2)
    assert result["inventory_issues"] == {"inventory_timeout": 1}
    assert result["http_issues"] == {"probe_timeout": 1}


def test_boundary_failure_does_not_establish_in_window_outage():
    obs = reading(sample(0), sample(500), sample(900), sample(1010, healthy=False))
    result = summary(obs)
    assert result["outage_samples"] == 1 and result["observed_outage_samples"] == 0
    assert result["coverage"]["reason"] == "late_boundary_outage"


def test_active_zero_calls_or_missing_usage_does_not_change_service_measurement():
    obs = reading(sample(0), sample(500), sample(1000))
    without_load = summary(obs, [], "active")
    with_load = summary(obs, [call(10, 10.5, inputs=None)], "active")
    assert without_load["qualified_window"] and with_load["qualified_window"]
    assert without_load["load"]["client_overlap_fraction"] == 0
    assert with_load["load"]["input_tokens"] is None and with_load["load"]["output_tokens"] == 3
    assert with_load["load"]["missing_input_token_counts"] == 1


def test_service_identity_replacement_and_missing_marker_exclude_window():
    obs = reading(sample(0), sample(500), sample(1000, uid="replacement", ready=0, healthy=False), finish=None)
    result = summary(obs)
    assert result["unknown_samples"] == 1 and result["observed_outage_samples"] == 0
    assert result["exclusions"] == ["service_uid_changed", "finish_marker_missing"]
    assert result["window_followup_ms"] is None


@pytest.mark.parametrize(("mode", "calls"), [
    ("unexpected", []), ("idle", [call(10, 11)]), ("active", [call(12, 11)]),
    ("active", [call(float("nan"), 11)]), ("active", [call(10, 11, inputs=True)]),
])
def test_rejects_invalid_load_metadata(mode, calls):
    with pytest.raises(ValueError):
        summary(reading(sample(0)), calls, mode)
