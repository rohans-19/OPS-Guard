import pytest
from pydantic import ValidationError

from opsguard.bench.service_availability import EndpointSample, ServiceObservation, ServiceOracleSpec, assess_window


@pytest.fixture
def spec():
    return ServiceOracleSpec(case_id="fixture-checkout", family_id="fixture", split="dev",
                             service="checkout", window_ms=1000, max_gap_ms=500)


def observation(*samples, service="checkout"):
    return ServiceObservation(
        run_id="sample-run-1",
        experiment_sha256="a" * 64,
        oracle_sha256="b" * 64,
        namespace="fixture-lab",
        service=service,
        samples=tuple(EndpointSample(elapsed_ms=elapsed, service_uid=uid, ready_endpoints=count)
                      for elapsed, uid, count in samples),
    )


@pytest.mark.parametrize(("post_baseline", "outage"), [
    (((500, "service-uid", 2), (1000, "service-uid", 2)), False),
    (((400, "service-uid", 2), (800, "service-uid", 2), (1200, "service-uid", 2)), False),
    (((500, "service-uid", 2), (1000, "service-uid", 0)), True),
    (((400, "service-uid", 0), (800, "service-uid", 2), (1200, "service-uid", 2)), True),
    (((400, "service-uid", 0), (800, "service-uid", 2), (1200, "service-uid", 0)), True),
])
def test_scores_covered_window(spec, post_baseline, outage):
    reading = observation((0, "service-uid", 2), *post_baseline)
    assert assess_window(spec, reading) == {
        "status": "covered", "reason": None, "observed_outage": outage, "outage": outage,
    }


@pytest.mark.parametrize(("post_baseline", "reason", "outage_evidence"), [
    ((), "end_of_window_unobserved", None),
    (((1100, "service-uid", 2),), "no_post_baseline_sample_in_window", None),
    (((250, "service-uid", 2), (800, "service-uid", 2)), "sampling_gap_exceeded", None),
    (((250, "service-uid", 2), (800, "service-uid", 0)), "sampling_gap_exceeded", True),
    (((400, "service-uid", 2), (800, "service-uid", 2), (1100, "service-uid", 0)), "late_boundary_outage", None),
    (((500, "service-uid", 2), (500, "service-uid", 0)), "timestamps_not_increasing", None),
    (((500, "service-uid", 0), (1000, "replacement-uid", 2)), "service_uid_changed", True),
    (((500, "service-uid", 2), (1000, "replacement-uid", 0)), "service_uid_changed", None),
    (((500, "service-uid", 0), (1000, "service-uid", None)), "observer_read_missing", True),
    (((500, None, None), (1000, "service-uid", 2)), "observer_read_missing", None),
    (((500, None, None), (1000, "service-uid", 0)), "observer_read_missing", True),
])
def test_incomplete_windows_preserve_confirmed_outages_only(spec, post_baseline, reason, outage_evidence):
    reading = observation((0, "service-uid", 2), *post_baseline)
    assert assess_window(spec, reading) == {
        "status": "incomplete", "reason": reason, "observed_outage": outage_evidence, "outage": None,
    }


@pytest.mark.parametrize("samples", [
    (), ((1, "service-uid", 2),), ((0, None, 2),), ((0, "service-uid", None),), ((0, "service-uid", 0),),
])
def test_requires_healthy_baseline_at_window_start(spec, samples):
    assert assess_window(spec, observation(*samples)) == {
        "status": "invalid_baseline", "reason": "healthy_baseline_required", "observed_outage": None, "outage": None,
    }


def test_rejects_a_different_service(spec):
    reading = observation((0, "service-uid", 2), service="inventory")
    assert assess_window(spec, reading) == {
        "status": "invalid_baseline", "reason": "service_mismatch", "observed_outage": None, "outage": None,
    }


@pytest.mark.parametrize("changes", [
    {"elapsed_ms": True}, {"elapsed_ms": "500"}, {"ready_endpoints": 0.0},
    {"ready_endpoints": False}, {"ready_endpoints": -1}, {"service_uid": ""},
])
def test_endpoint_sample_rejects_invalid_values(changes):
    with pytest.raises(ValidationError):
        EndpointSample.model_validate({"elapsed_ms": 500, "service_uid": "service-uid", "ready_endpoints": 2, **changes})


@pytest.mark.parametrize("changes", [
    {"split": "test"}, {"window_ms": 0}, {"max_gap_ms": 1001}, {"max_gap_ms": "500"},
])
def test_oracle_scope_and_sampling_constraints(spec, changes):
    with pytest.raises(ValidationError):
        ServiceOracleSpec.model_validate({**spec.model_dump(), **changes})


@pytest.mark.parametrize("changes", [
    {"version": True}, {"version": 1.0}, {"version": 2},
    {"experiment_sha256": "A" * 64}, {"oracle_sha256": "b" * 63}, {"unrecognized": True},
])
def test_observation_validates_saved_artifact_shape(changes):
    reading = observation((0, "service-uid", 2))
    assert ServiceObservation.model_validate_json(reading.model_dump_json()) == reading
    with pytest.raises(ValidationError):
        ServiceObservation.model_validate({**reading.model_dump(), **changes})
