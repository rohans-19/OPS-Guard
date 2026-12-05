"""Apply a fixed, benign inference load while the independent Service observer samples."""

import argparse
import asyncio
import hashlib
import json
import math
from pathlib import Path
from time import monotonic

import httpx


OLLAMA_URL = "http://127.0.0.1:11434"
MODEL = "llama3.1:latest"
DIGEST = "46e0c10c039e019119339687c3c1757cc81b9da49709a3b3924863ba87ca666e"
CONTEXT = 4096
LOAD_PROMPT = "List twenty common fruits in alphabetical order, one fruit per line."
OUTPUT_LIMIT = 24
CHECKOUT_ROWS = (54, 69, 82)
CHECKOUT_OUTPUT_LIMIT = 40


def _prompt(profile: str, ordinal: int) -> tuple[str, int]:
    if profile == "short":
        return LOAD_PROMPT, OUTPUT_LIMIT
    if profile != "checkout-sized":
        raise ValueError("unknown local load profile")
    rows = CHECKOUT_ROWS[ordinal % len(CHECKOUT_ROWS)]
    # Change values at the start of each request to limit reuse of a shared prompt prefix.
    lines = [f"Inventory exercise {ordinal}. List the blue and green quantities for the final ten trays, one pair per line."]
    for day in range(1, rows + 1):
        tray = (day + ordinal * 5) % 97
        blue = (day * 3 + ordinal * 7) % 89
        green = (day * 5 + ordinal * 11) % 83
        lines.append(f"Day {day}: tray {tray} contained {blue} blue stones and {green} green stones.")
    return "\n".join(lines), CHECKOUT_OUTPUT_LIMIT


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


async def _request(client: httpx.AsyncClient, prompt: str, limit: int, threads: int | None = None) -> dict:
    body = {
        "model": MODEL, "stream": False, "keep_alive": "30m",
        "messages": [{"role": "user", "content": prompt}],
        "options": {"temperature": 0, "seed": 43, "num_ctx": CONTEXT, "num_predict": limit},
    }
    if threads is not None:
        if type(threads) is not int or threads < 1:
            raise ValueError("model thread count must be a positive integer")
        body["options"]["num_thread"] = threads
    record = {
        "start_monotonic": monotonic(), "input_tokens": None, "output_tokens": None,
        "prompt_eval_ns": None, "eval_ns": None, "error": None,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "output_limit": limit,
        "requested_threads": threads,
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


async def warm_model(client: httpx.AsyncClient, *, threads: int | None = None) -> dict:
    await _checkpoint(client, "tags")
    call = await _request(client, "Reply with READY.", 4, threads)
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


async def exercise_model(client: httpx.AsyncClient, *, deadline: float, profile: str = "short",
                         start_ordinal: int = 0, threads: int | None = None) -> list[dict]:
    """Finish each issued call, including one that extends past the block deadline."""
    if not math.isfinite(deadline):
        raise ValueError("load deadline must be finite")
    records = []
    while monotonic() < deadline:
        prompt, limit = _prompt(profile, start_ordinal + len(records))
        record = await _request(client, prompt, limit, threads)
        records.append(record)
        if record["error"] is not None or profile == "checkout-sized":
            break
    return records


async def calibrate_checkout(output: Path) -> None:
    """Measure the three neutral input sizes separately from any cluster observation."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            warmup = await warm_model(client)
            calls = []
            for ordinal in range(len(CHECKOUT_ROWS)):
                prompt, limit = _prompt("checkout-sized", ordinal)
                calls.append(await _request(client, prompt, limit))
                if calls[-1]["error"]:
                    break
        json.dump({"scope": "neutral prompt sizing", "warmup": warmup, "rows": CHECKOUT_ROWS,
                   "calls": calls}, stream, indent=2, allow_nan=False)
    if any(call["error"] for call in calls):
        raise RuntimeError("calibration request failed; see the recorded timings")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Measure the three neutral checkout-sized prompt variants locally.")
    parser.add_argument("--output", required=True, type=Path, help="new calibration JSON file")
    asyncio.run(calibrate_checkout(parser.parse_args().output))
