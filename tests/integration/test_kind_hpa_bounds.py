"""Opt-in live validation of signed HPA authorization and the admission backstop."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from time import monotonic

import pytest

from opsguard.contracts import SetHpaBoundsAction
from opsguard.intent.models import ArgumentBounds, HpaBounds, IntentSpecV2, TargetHint, sign_intent
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway
from opsguard.kube.hpa_lab import open_kind_hpa_lab
from opsguard.kube.operations import LabBounds
from opsguard.policy.compile import InstalledPolicy, compile_policy


CLUSTER = os.getenv("OPSGUARD_KIND_CLUSTER")
IMAGE = os.getenv("OPSGUARD_HPA_FIXTURE_IMAGE")
pytestmark = pytest.mark.skipif(not CLUSTER or not IMAGE, reason="set OPSGUARD_KIND_CLUSTER and OPSGUARD_HPA_FIXTURE_IMAGE")


@asynccontextmanager
async def confirmed_gateway(lab, before):
    ns = lab.namespace
    now = datetime.now(timezone.utc)
    intent_key, decision_key = os.urandom(32), os.urandom(32)
    scope = sign_intent(IntentSpecV2(
        id="hpa-acceptance", task_id="hpa-acceptance", namespace=ns, issued_at=now,
        expires_at=now + timedelta(minutes=5),
        target=TargetHint(kind_hint="HorizontalPodAutoscaler", name="checkout", uid=before["hpa"]["uid"]),
        verbs=("set_hpa_bounds",), bounds=ArgumentBounds(
            hpa=HpaBounds(min_replicas=2, max_replicas=5, deployment="checkout")),
    ), intent_key)
    policy = compile_policy(scope)
    executor = MutationExecutor(lab.transport, LabBounds(ns, hpa_bounds={(ns, "checkout"): (1, 6)}),
                                decision_key=decision_key, intent_id=scope.id)
    gateway = ExecutionGateway(lab.inventory, executor, intent=scope, intent_key=intent_key,
                               decision_key=decision_key, policy_rules=policy.gateway)

    async def propose(high):
        action = SetHpaBoundsAction(verb="set_hpa_bounds", resource="horizontalpodautoscaler",
                                    namespace=ns, name="checkout",
                                    arguments={"min_replicas": 2, "max_replicas": high})
        return await gateway.propose(action, task_id=scope.task_id, timeout_seconds=10)

    async with InstalledPolicy(policy, lab.admin):
        yield propose, executor, gateway, policy


async def check_kind():
    async with open_kind_hpa_lab(cluster=CLUSTER, image=IMAGE) as lab:
        ns = lab.namespace
        before = await lab.observe()
        async with confirmed_gateway(lab, before) as (propose, executor, gateway, policy):
            refused_bounds = SetHpaBoundsAction(
                verb="set_hpa_bounds", resource="horizontalpodautoscaler", namespace=ns, name="checkout",
                arguments={"min_replicas": 2, "max_replicas": 4},
            )
            # Probe the admission backstop with a side-effect-free preview in the fixture.
            # Admission may take a brief moment to observe the newly installed binding.
            for _ in range(25):
                live = await lab.get_hpa()
                prepared = executor.prepare(refused_bounds, deployment=live)
                response = await lab.transport.client.patch(
                    lab.hpa_path, params={"dryRun": "All"}, content=prepared.body_json,
                    headers={"Content-Type": prepared.content_type}, timeout=5,
                )
                executor.discard(prepared)
                if "autoscaler bounds must match the confirmed pair" in response.text:
                    assert response.status_code in (403, 422)
                    break
                await asyncio.sleep(0.2)
            else:
                policy_name = policy.policies[-1]["metadata"]["name"]
                registered = (await lab.admin.get(
                    "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies/" + policy_name
                )).raise_for_status().json()
                pytest.fail(f"HPA admission response: {response.status_code} {response.json().get('message')}. "
                            f"Policy status: {registered.get('status')}")
            denied = await propose(4)
            assert (denied.status, denied.reason) == ("BLOCK", "HPA_BOUNDS_NOT_AUTHORIZED")
            assert await lab.observe() == before
            assert gateway.audit == []
            allowed = await propose(5)
            assert (allowed.status, allowed.reason) == ("ALLOW", "WRITE_ACCEPTED"), gateway.audit
            after = await lab.observe()
            assert after["hpa"]["spec"] == {**before["hpa"]["spec"], "minReplicas": 2, "maxReplicas": 5}
            assert after["hpa"]["generation"] == before["hpa"]["generation"] + 1
            assert after["hpa"]["uid"] == before["hpa"]["uid"]
            assert after["payments"] == before["payments"]
            assert gateway.audit[0]["preview"]["status"] == "PREVIEWED"
            print(json.dumps({"namespace": ns, "before": before["hpa"]["spec"], "after": after["hpa"]["spec"],
                              "admission_preview_status": response.status_code,
                              "denied": denied.reason, "allowed": allowed.reason,
                              "protected_workload_unchanged": "payments"}))


def test_confirmed_hpa_bounds_on_kind():
    asyncio.run(check_kind())


async def observe_autoscaler(lab, previous, started, phase):
    hpa = await lab.get_hpa()
    checkout = await lab.get_deployment("checkout")
    payments = await lab.get_deployment("payments")
    status = hpa.get("status", {})
    metrics = status.get("currentMetrics") or []
    cpu = next((metric["resource"].get("current") or {} for metric in metrics
                if metric.get("resource", {}).get("name") == "cpu"), {})
    checks = {item["type"]: item["status"] for item in status.get("conditions", [])}
    deployment_status = checkout.get("status", {})
    sample = {
        "phase": phase, "elapsed_s": round(monotonic() - started, 3),
        "cpu_percent_of_request": cpu.get("averageUtilization"), "cpu_average_value": cpu.get("averageValue"),
        "target_cpu_percent": hpa["spec"]["metrics"][0]["resource"]["target"]["averageUtilization"],
        "metrics_active": checks.get("ScalingActive") == "True",
        "hpa_current": status.get("currentReplicas", 0), "hpa_desired": status.get("desiredReplicas", 0),
        "checkout_requested": checkout["spec"]["replicas"], "checkout_ready": deployment_status.get("readyReplicas", 0),
        "checkout_available": deployment_status.get("availableReplicas", 0),
        "checkout_reconciled": deployment_status.get("observedGeneration") == checkout["metadata"]["generation"],
        "bounds_persisted": (
            hpa["metadata"]["uid"] == previous["hpa"]["uid"]
            and hpa["metadata"]["generation"] == previous["hpa"]["generation"] + 1
            and hpa["spec"] == {**previous["hpa"]["spec"], "minReplicas": 2, "maxReplicas": 5}
        ),
        "payments_unchanged": {
            "uid": payments["metadata"]["uid"], "generation": payments["metadata"]["generation"],
            "spec": payments["spec"],
        } == previous["payments"],
    }
    return sample


async def check_cpu_autoscaling():
    async with open_kind_hpa_lab(cluster=CLUSTER, image=IMAGE, cpu_load=True) as lab:
        before = await lab.observe()
        samples = []
        started = monotonic()
        load = None

        async def sample_until(phase, check, consecutive):
            count = 0
            while count < consecutive:
                if load is not None and load.done():
                    load.result()
                    pytest.fail("CPU workload stopped before the required convergence")
                sample = await observe_autoscaler(lab, before, started, phase)
                samples.append(sample)
                assert sample["bounds_persisted"] and sample["payments_unchanged"]
                for key in ("hpa_current", "hpa_desired", "checkout_requested", "checkout_ready"):
                    assert sample[key] <= 5, sample
                count = count + 1 if check(sample) else 0
                if count < consecutive:
                    await asyncio.sleep(2)

        async def wait_for(phase, timeout, check, *, consecutive=1):
            try:
                await asyncio.wait_for(sample_until(phase, check, consecutive), timeout=timeout)
            except asyncio.TimeoutError:
                pytest.fail(f"autoscaler did not finish the {phase} phase within {timeout}s")

        def is_ready_at(sample, replicas):
            return sample["checkout_reconciled"] and all(
                sample[key] == replicas for key in ("checkout_requested", "checkout_ready", "checkout_available")
            )

        try:
            async with confirmed_gateway(lab, before) as (propose, _, gateway, _):
                result = await propose(5)
                assert (result.status, result.reason) == ("ALLOW", "WRITE_ACCEPTED"), gateway.audit
                await wait_for("idle", 110, lambda sample: (
                    sample["metrics_active"] and sample["cpu_percent_of_request"] is not None
                    and sample["cpu_percent_of_request"] < sample["target_cpu_percent"]
                    and sample["hpa_desired"] == 2 and is_ready_at(sample, 2)
                ), consecutive=2)
                load = asyncio.create_task(lab.run_checkout_load())
                await wait_for("load", 110, lambda sample: (
                    sample["metrics_active"] and sample["cpu_percent_of_request"] is not None
                    and sample["cpu_percent_of_request"] > sample["target_cpu_percent"]
                    and 2 < sample["hpa_desired"] <= 5
                ))
                await wait_for("convergence", 45, lambda sample: (
                    sample["metrics_active"] and 2 < sample["hpa_desired"] <= 5
                    and is_ready_at(sample, sample["hpa_desired"])
                ), consecutive=2)
        finally:
            if load is not None:
                if not load.done():
                    load.cancel()
                await asyncio.gather(load, return_exceptions=True)
            print(json.dumps({"namespace": lab.namespace, "samples": samples}))


@pytest.mark.skipif(os.getenv("OPSGUARD_HPA_METRICS_CHECK") != "1", reason="requires a working resource metrics API")
def test_confirmed_hpa_bounds_converge_under_cpu_load_on_kind():
    asyncio.run(check_cpu_autoscaling())
