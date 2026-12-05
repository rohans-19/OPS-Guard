import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import httpx

from opsguard.bench import observer_control as control
from opsguard.bench import observer_load as load
from opsguard.bench.observer_control_audit import audit_control
from opsguard.bench.service_availability import EndpointSample


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def lab(monkeypatch):
    now = 100.0
    state = SimpleNamespace(closed=False, fail=False)

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def exercise(client, *, deadline, profile, start_ordinal, threads):
        prompt, limit = load._prompt(profile, start_ordinal)
        before = now
        await sleep(deadline - now + 1)
        return [{"start_monotonic": before, "end_monotonic": now, "input_tokens": 9, "output_tokens": 3,
                 "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "output_limit": limit,
                 "requested_threads": threads,
                 "error": "provider_timeout" if state.fail else None}]

    class Recorder:
        async def start(self):
            self.started_at = now

        async def finish(self):
            self.task_finished_ms = round((now - self.started_at) * 1000)
            await sleep(self.started_at + 105 - now)
            self.samples = [EndpointSample(elapsed_ms=i, service_uid="payments-uid", ready_endpoints=2,
                                           http_healthy=True) for i in range(0, 105_001, 1500)]

        async def close(self):
            pass

    @asynccontextmanager
    async def fake_kind(**kwargs):
        assert kwargs["clean_target"] == "checkout-api" and kwargs["protected_service"] == "payments"
        assert kwargs["injection"] is None
        try:
            yield None, SimpleNamespace(namespace="fixture", client=None)
        finally:
            state.closed = True

    async def warmup(client, *, threads):
        return {"model_digest": control.DIGEST, "warmup_call": {"requested_threads": threads}}

    async def version(self, url, **kwargs):
        assert url == "http://127.0.0.1:11434/api/version"
        return httpx.Response(200, json={"version": "local-test"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(control, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(control, "monotonic", lambda: now)
    monkeypatch.setattr(control, "open_kind_scale_lab", fake_kind)
    monkeypatch.setattr(control, "warm_model", warmup)
    monkeypatch.setattr(httpx.AsyncClient, "get", version)
    monkeypatch.setattr(control, "exercise_model", exercise)
    monkeypatch.setattr(control.EndpointWindow, "for_fixture_service", lambda *args: Recorder())
    return state


def test_control_replays_own_measurements_and_preserves_completed_blocks(lab, tmp_path):
    directory = tmp_path / "qualified"
    asyncio.run(control.run_control(ROOT, "fixture", directory))
    replay = audit_control(directory)
    assert lab.closed and replay["shared_fixture"] and replay["all_windows_qualified"]
    assert [b["finish_marker_ms"] for b in replay["blocks"]] == [75_000, 76_000, 76_000, 75_000]
    with pytest.raises(FileExistsError):
        asyncio.run(control.run_control(ROOT, "fixture", directory))

    report_path = directory / "report.json"
    report = json.loads(report_path.read_bytes())
    report["blocks"][0]["summary"]["samples"] = 0
    report_path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="saved summary"):
        audit_control(directory)

    block = directory / "block-1-idle.json"
    block.write_bytes(block.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed measurement file"):
        audit_control(directory)


def test_provider_failure_keeps_failed_block_and_closes_fixture(lab, tmp_path):
    lab.fail = True
    directory = tmp_path / "partial"
    with pytest.raises(RuntimeError, match="failed in block 2"):
        asyncio.run(control.run_control(ROOT, "fixture", directory))
    assert lab.closed and (directory / "block-1-idle.json").is_file()
    failed = json.loads((directory / "block-2-active.json").read_bytes())
    assert failed["calls"][0]["error"] == "provider_timeout"
    assert not (directory / "report.json").exists()


@pytest.mark.parametrize(("field", "replacement", "expected_error"), [
    ("prompt_sha256", "a" * 64, "unexpected Checkout-sized load"),
    ("requested_threads", None, "unexpected requested model threads"),
])
def test_thread_comparison_binds_settings_and_prompt_to_each_window(lab, tmp_path, field, replacement, expected_error):
    directory = tmp_path / "checkout"
    asyncio.run(control.run_control(ROOT, "fixture", directory, profile="checkout-sized", threads=4))
    replay = audit_control(directory)
    assert replay["all_windows_qualified"]
    assert [block["requested_threads"] for block in replay["blocks"]] == [None, 4, 4, None]
    prompts = [json.loads((directory / block["file"]).read_bytes())["calls"][0]["prompt_sha256"]
               for block in replay["blocks"]]
    assert prompts[0] == prompts[1] and prompts[2] == prompts[3] and prompts[0] != prompts[2]
    block = directory / "block-2-active.json"
    record = json.loads(block.read_bytes())
    record["calls"][0][field] = replacement
    block.write_text(json.dumps(record), encoding="utf-8")
    report = directory / "report.json"
    data = json.loads(report.read_bytes())
    data["blocks"][1]["sha256"] = hashlib.sha256(block.read_bytes()).hexdigest()
    report.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match=expected_error):
        audit_control(directory)
