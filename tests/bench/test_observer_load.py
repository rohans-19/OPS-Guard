import asyncio
import hashlib
import json
from unittest.mock import Mock

import httpx
import pytest

from opsguard.bench import observer_load as load


def _reply(**changes):
    return {"done": True, "model": load.MODEL, "message": {"content": "private reply text"},
            "prompt_eval_count": 9, "eval_count": 4, **changes}


def _scenario(handler, action):
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False) as client:
            return await action(client)
    return asyncio.run(exercise())


@pytest.mark.parametrize(("installed", "resident", "context", "expected_calls"), [
    ("different", load.DIGEST, load.CONTEXT, ["/api/tags"]),
    (load.DIGEST, "different", load.CONTEXT, ["/api/tags", "/api/chat", "/api/ps"]),
    (load.DIGEST, load.DIGEST, 2048, ["/api/tags", "/api/chat", "/api/ps"]),
    (load.DIGEST, load.DIGEST, load.CONTEXT, ["/api/tags", "/api/chat", "/api/ps"]),
])
def test_warmup_requires_pinned_installed_and_resident_checkpoint(installed, resident, context, expected_calls):
    paths = []

    def handler(request):
        assert request.url.host == "127.0.0.1"
        paths.append(request.url.path)
        if request.url.path == "/api/chat":
            return httpx.Response(200, json=_reply())
        digest = installed if request.url.path == "/api/tags" else resident
        return httpx.Response(200, json={"models": [{"name": load.MODEL, "digest": digest, "context_length": context,
                                                     "size_vram": 0, "details": {"quantization_level": "Q4_K_M"}}]})

    if (installed, resident, context) != (load.DIGEST, load.DIGEST, load.CONTEXT):
        with pytest.raises(ValueError):
            _scenario(handler, load.warm_model)
    else:
        evidence = _scenario(handler, load.warm_model)
        assert evidence["model_digest"] == load.DIGEST and evidence["size_vram"] == 0
        assert evidence["warmup_call"]["input_tokens"] == 9
        assert "private reply text" not in json.dumps(evidence)
    assert paths == expected_calls


def test_keeps_completed_overrun_and_missing_counts_without_a_second_request(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(load, "monotonic", lambda: clock[0])

    def handler(request):
        body = json.loads(request.content)
        assert body["messages"][0]["content"] == load.LOAD_PROMPT
        assert "num_thread" not in body["options"]
        assert body["options"]["num_predict"] == load.OUTPUT_LIMIT and body["stream"] is False
        assert clock[0] == 10.0
        clock[0] = 18.0
        return httpx.Response(200, json=_reply(prompt_eval_count=True, eval_count=None))

    record, = _scenario(handler, lambda client: load.exercise_model(client, deadline=15.0))
    assert (record["start_monotonic"], record["end_monotonic"]) == (10.0, 18.0)
    assert record["error"] is None and record["input_tokens"] is None and record["output_tokens"] is None
    assert "private reply text" not in json.dumps(record)


@pytest.mark.parametrize(("failure", "reason"), [
    (httpx.ReadTimeout("private error"), "provider_timeout"),
    (httpx.ReadError("private error"), "provider_transport_error"),
    (httpx.Response(503, text="private error"), "provider_http_503"),
    (httpx.Response(200, json=_reply(done=False)), "provider_invalid_reply"),
    (httpx.Response(200, json=_reply(model="different")), "provider_invalid_reply"),
])
def test_preserves_completed_calls_and_stops_on_provider_failure(monkeypatch, failure, reason):
    clock = [0.0]
    monkeypatch.setattr(load, "monotonic", lambda: clock[0])

    def handler(request):
        clock[0] += 1
        if clock[0] == 1:
            return httpx.Response(200, json=_reply())
        assert clock[0] == 2
        if isinstance(failure, Exception):
            raise failure
        return failure

    records = _scenario(handler, lambda client: load.exercise_model(client, deadline=10))
    assert [record["error"] for record in records] == [None, reason]
    assert records[0]["output_tokens"] == 4 and records[1]["output_tokens"] is None
    assert "private" not in json.dumps(records)


def test_no_work_is_started_after_cutoff(monkeypatch):
    handler = Mock()
    monkeypatch.setattr(load, "monotonic", lambda: 2.0)
    assert _scenario(handler, lambda client: load.exercise_model(client, deadline=2.0)) == []
    handler.assert_not_called()


def test_checkout_control_sends_one_distinct_54_row_request_per_active_block(monkeypatch):
    now = [0.0]
    sent = []
    monkeypatch.setattr(load, "monotonic", lambda: now[0])

    def handler(request):
        body = json.loads(request.content)
        assert body["options"]["num_predict"] == load.CHECKOUT_OUTPUT_LIMIT
        assert body["options"]["num_thread"] == 4
        sent.append(body["messages"][0]["content"])
        now[0] += 1
        return httpx.Response(200, json=_reply())

    records = []
    for ordinal in (3, 6):
        only_call, = _scenario(handler, lambda client: load.exercise_model(
            client, deadline=4, profile="checkout-sized", start_ordinal=ordinal, threads=4))
        records.append(only_call)
    assert [len(prompt.splitlines()) - 1 for prompt in sent] == [54, 54]
    assert len(set(sent)) == 2
    assert [record["prompt_sha256"] for record in records] == [
        hashlib.sha256(prompt.encode()).hexdigest() for prompt in sent
    ]


def test_caller_cancellation_propagates(monkeypatch):
    monkeypatch.setattr(load, "monotonic", lambda: 1.0)

    async def handler(request):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        _scenario(handler, lambda client: load.exercise_model(client, deadline=2.0))
