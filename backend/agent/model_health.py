"""
Which chat models are answering right now.

NVIDIA NIM models don't only fail by returning an error; some accept the
request and then send nothing at all, for minutes (GLM, Kimi and MiniMax did
exactly that on 2026-12-22 and 23). An error falls back in a second; silence
holds the user's reply hostage until a timeout. So each model gets a tiny
streamed probe, timed to its first byte, and the result is cached:

  - /models reports it, so the dropdown can grey out a model that isn't
    answering instead of letting the user pick it;
  - the chat skips straight to a fallback for a model known to be down,
    rather than waiting out the timeout to rediscover it.

Models on a free tier with a small daily quota (Groq allows 100 requests a
day per model) are checked by listing the provider's models instead, which
costs nothing; a chat probe every ten minutes would spend the day's quota on
its own. A hang or a spent quota on those still shows up: the chat records
it when a real call times out or is rate-limited.

Results are kept MODEL_HEALTH_TTL seconds (failures half as long, so a model
that recovers comes back sooner). A refresh runs at startup and whenever
/models finds the results stale; it never blocks a request. A chat call that
times out also marks its model down. Set MODEL_HEALTH=off to disable probing.
"""

import asyncio
import os
import time
from typing import Any, Dict, Optional

TTL = float(os.getenv("MODEL_HEALTH_TTL", "600"))
PROBE_TIMEOUT = float(os.getenv("MODEL_HEALTH_TIMEOUT", "20"))
ENABLED = os.getenv("MODEL_HEALTH", "on").strip().lower() != "off"

# key -> {"ok": bool, "first_byte_s": float | None, "checked_at": float, "error": str | None}
_status: Dict[str, Dict[str, Any]] = {}
_refreshing: Optional[asyncio.Task] = None


def _fresh(entry: Dict[str, Any], now: float) -> bool:
    ttl = TTL if entry["ok"] else TTL / 2
    return now - entry["checked_at"] < ttl


def status(key: str) -> Optional[bool]:
    """True if the model answered its last probe, False if it didn't, None if
    there's no recent result."""
    entry = _status.get(key)
    if not entry or not _fresh(entry, time.time()):
        return None
    return entry["ok"]


def is_down(key: str) -> bool:
    return status(key) is False


def record(key: str, ok: bool, first_byte_s: Optional[float] = None, error: Optional[str] = None) -> None:
    _status[key] = {"ok": ok, "first_byte_s": first_byte_s, "checked_at": time.time(), "error": error}


async def _probe_listing(key: str, spec: Dict[str, Any]) -> None:
    """Up if the provider answers its model list and still offers this model."""
    import httpx

    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(PROBE_TIMEOUT, connect=10.0)) as client:
            r = await client.get(
                spec["base_url"].rstrip("/") + "/models",
                headers={"Authorization": f"Bearer {spec['api_key']}"},
            )
        if r.status_code != 200:
            record(key, False, error=f"models list returned {r.status_code}")
            return
        ids = {str(m.get("id", "")).removeprefix("models/") for m in r.json().get("data", [])}
        if spec["model"].removeprefix("models/") in ids:
            record(key, True, round(time.monotonic() - started, 2))
        else:
            record(key, False, error=f"{spec['model']} is no longer offered")
    except Exception as e:
        record(key, False, error=f"{type(e).__name__}: {str(e)[:120]}")


async def _probe(key: str) -> None:
    from openai import AsyncOpenAI
    import httpx
    from agent.models import get_model

    spec = get_model(key)
    if spec.get("health_probe") == "list":
        await _probe_listing(key, spec)
        return
    client = AsyncOpenAI(
        api_key=spec["api_key"], base_url=spec["base_url"], max_retries=0,
        timeout=httpx.Timeout(PROBE_TIMEOUT, connect=10.0),
    )
    started = time.monotonic()
    try:
        stream = await client.chat.completions.create(
            model=spec["model"],
            messages=[{"role": "user", "content": "Reply with the word OK."}],
            max_tokens=16,
            stream=True,
            extra_body=spec.get("extra_body") or None,
        )
        async for _ in stream:
            # The first chunk is all we need: the model is answering.
            record(key, True, round(time.monotonic() - started, 2))
            await stream.close()
            return
        record(key, False, error="empty stream")
    except Exception as e:
        record(key, False, error=f"{type(e).__name__}: {str(e)[:120]}")
    finally:
        await client.close()


async def refresh() -> Dict[str, Dict[str, Any]]:
    """Probe every offered model at once (so a full refresh takes about
    PROBE_TIMEOUT at worst) and return the new results."""
    from agent.models import model_keys

    keys = model_keys()
    await asyncio.gather(*(_probe(k) for k in keys), return_exceptions=True)
    for k in keys:
        entry = _status.get(k)
        if entry:
            note = f"{entry['first_byte_s']}s" if entry["ok"] else entry["error"]
            print(f"  Model health: {k} {'ok' if entry['ok'] else 'DOWN'} ({note})")
    return {k: _status.get(k) for k in keys}


def refresh_if_stale() -> None:
    """Start a background refresh when any result is missing or old. Never waits."""
    global _refreshing
    if not ENABLED or (_refreshing and not _refreshing.done()):
        return
    from agent.models import model_keys

    if all(status(k) is not None for k in model_keys()):
        return
    try:
        _refreshing = asyncio.get_running_loop().create_task(refresh())
    except RuntimeError:
        pass  # no event loop (a sync caller); the next request will start it
