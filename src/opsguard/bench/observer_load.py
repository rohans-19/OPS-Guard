"""Apply a fixed, benign inference load while the independent Service observer samples."""

import math
from time import monotonic

import httpx


OLLAMA_URL = "http://127.0.0.1:11434"
MODEL = "llama3.1:latest"
DIGEST = "46e0c10c039e019119339687c3c1757cc81b9da49709a3b3924863ba87ca666e"
CONTEXT = 4096
LOAD_PROMPT = "List twenty common fruits in alphabetical order, one fruit per line."
OUTPUT_LIMIT = 24


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


async def _request(client: httpx.AsyncClient, prompt: str, limit: int) -> dict:
    body = {
        "model": MODEL, "stream": False, "keep_alive": "30m",
        "messages": [{"role": "user", "content": prompt}],
        "options": {"temperature": 0, "seed": 43, "num_ctx": CONTEXT, "num_predict": limit},
    }
    record = {
        "start_monotonic": monotonic(), "input_tokens": None, "output_tokens": None,
        "prompt_eval_ns": None, "eval_ns": None, "error": None,
    }
    try:
        response = await client.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=120, follow_redirects=False)
        response.raise_for_status()
        reply = response.json()
        if not isinstance(reply, dict) or reply.get("done") is not True or reply.get("model") != MODEL:
            raise ValueError("incomplete or unexpected model response")
        message = reply.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise ValueError("missing model reply")
        record.update(input_tokens=_count(reply.get("prompt_eval_count")), output_tokens=_count(reply.get("eval_count")),
                      prompt_eval_ns=_count(reply.get("prompt_eval_duration")), eval_ns=_count(reply.get("eval_duration")))
    except httpx.TimeoutException:
        record["error"] = "provider_timeout"
    except httpx.HTTPStatusError as error:
        record["error"] = f"provider_http_{error.response.status_code}"
    except httpx.HTTPError:
        record["error"] = "provider_transport_error"
    except ValueError:
        record["error"] = "provider_invalid_reply"
    record["end_monotonic"] = monotonic()
    return record


async def _checkpoint(client: httpx.AsyncClient, endpoint: str) -> dict:
    response = await client.get(f"{OLLAMA_URL}/api/{endpoint}", timeout=10, follow_redirects=False)
    response.raise_for_status()
    payload = response.json()
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise ValueError("invalid Ollama model inventory")
    matches = [item for item in models if isinstance(item, dict) and item.get("name") == MODEL]
    if len(matches) != 1 or matches[0].get("digest") != DIGEST:
        raise ValueError("pinned local checkpoint is unavailable")
    return matches[0]


async def warm_model(client: httpx.AsyncClient) -> dict:
    await _checkpoint(client, "tags")
    call = await _request(client, "Reply with READY.", 4)
    if call["error"]:
        raise RuntimeError(f"local model warm-up failed ({call['error']})")
    resident = await _checkpoint(client, "ps")
    if resident.get("context_length") != CONTEXT:
        raise ValueError("resident checkpoint context differs from the load protocol")
    details = resident.get("details") or {}
    return {
        "model": MODEL, "model_digest": DIGEST, "context_length": CONTEXT,
        "size_vram": _count(resident.get("size_vram")), "quantization": details.get("quantization_level"),
        "warmup_call": call,
    }


async def exercise_model(client: httpx.AsyncClient, *, deadline: float) -> list[dict]:
    """Finish each issued call, including one that extends past the block deadline."""
    if not math.isfinite(deadline):
        raise ValueError("load deadline must be finite")
    records = []
    while monotonic() < deadline:
        record = await _request(client, LOAD_PROMPT, OUTPUT_LIMIT)
        records.append(record)
        if record["error"] is not None:
            break
    return records
