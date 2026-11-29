"""Hourly speed check for the models served by the second source (owner's call 2026-11-29: once an hour).

A new model has no traffic yet, so the catalog showed a dash where its speed should be. Once an
hour every listed, enabled model with provider `omni` gets one tiny request; how long it took and
whether it answered go to `model_probes`. The catalog uses these only while a model has too few
real requests of its own (routes_account._real_speed), and labels the figure as a check.

Not checked:
  * the economy (web-chat) models: automated traffic on a schedule invites captchas there, and
    they already have real traffic;
  * pictures and clips: a check would cost a real generation.

Nothing is billed: the check talks to the source directly, not through the gateway.
"""
from __future__ import annotations

import asyncio
import logging
import time

from fastapi.concurrency import run_in_threadpool

from . import capacity, catalog, refine
from .db import Database

log = logging.getLogger("gateway.model_probe")

INTERVAL = 3600          # once an hour, as the owner chose
FIRST_DELAY = 90         # after a restart, give the source a moment before the first round
GAP = 2.0                # seconds between two models, so a round never arrives as a burst
TIMEOUT = 60.0
KEEP_SECONDS = 7 * 86400
WINDOW = 24              # the figure is the median of the last day of checks
PROMPT = "Reply with exactly one word: ok"


def targets(db: Database) -> list[dict]:
    rows = db.all("SELECT id, upstream_name FROM models WHERE enabled=1 AND listed=1 AND provider='omni' ORDER BY id")
    return [dict(r) for r in rows if not catalog.reserved_id(r["id"])]


def record(db: Database, model_id: str, ok: bool, latency_ms: int | None, error: str | None) -> None:
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO model_probes(model, ts, ok, latency_ms, error) VALUES (?,?,?,?,?)",
                  (model_id, now, int(ok), latency_ms, (error or "")[:200] or None))
        c.execute("DELETE FROM model_probes WHERE ts < ?", (now - KEEP_SECONDS,))


def _start_round(db: Database) -> bool:
    """Allow one scheduled round per interval across workers and restarts."""
    with db.tx() as c:
        now = int(time.time())
        last = db.scalar("SELECT value FROM settings WHERE key='last_model_probe_at'", default="0")
        if last.isdecimal() and now - int(last) < INTERVAL:
            return False
        c.execute("""INSERT INTO settings(key, value) VALUES ('last_model_probe_at', ?)
                     ON CONFLICT (key) DO UPDATE SET value=excluded.value""", (str(now),))
        return True


async def probe_once(app) -> int:
    """One round over every target. Returns how many models were checked."""
    db = app.state.db
    settings = await run_in_threadpool(db.get_settings)
    if not capacity.omni_ready(settings):
        return 0
    base = settings["omni_base_url"].rstrip("/")
    headers = {"Authorization": f"Bearer {settings['omni_api_key']}", "User-Agent": refine.USER_AGENT}
    rows = await run_in_threadpool(targets, db)
    if not rows or not await run_in_threadpool(_start_round, db):
        return 0
    for i, row in enumerate(rows):
        if i:
            await asyncio.sleep(GAP)
        started = time.monotonic()
        ok, error = False, None
        try:
            r = await app.state.ext_http.post(
                base + "/chat/completions", headers=headers, timeout=TIMEOUT,
                json={"model": row["upstream_name"], "max_tokens": 16, "stream": False,
                      "messages": [{"role": "user", "content": PROMPT}]})
            if r.status_code == 200:
                ok = bool((r.json().get("choices") or [{}])[0].get("message"))
                error = None if ok else "empty answer"
            else:
                error = f"HTTP {r.status_code}"
        except Exception as e:  # a check must never take the loop down
            error = type(e).__name__
        latency = round((time.monotonic() - started) * 1000)
        await run_in_threadpool(record, db, row["id"], ok, latency if ok else None, error)
    return len(rows)


async def loop(app) -> None:
    await asyncio.sleep(FIRST_DELAY)
    while True:
        try:
            n = await probe_once(app)
            log.info("model speed check: %d models", n)
        except Exception as e:
            log.warning("model speed check: %s", type(e).__name__)
        await asyncio.sleep(INTERVAL)


def speed(db: Database, model_id: str) -> dict | None:
    """The catalog's speed fields from the last day of checks, or None without a successful one."""
    rows = db.all("SELECT ok, latency_ms FROM model_probes WHERE model=? ORDER BY ts DESC LIMIT ?",
                  (model_id, WINDOW))
    ok = sorted(r["latency_ms"] for r in rows if r["ok"] and r["latency_ms"] is not None)
    if not ok:
        return None
    mid = len(ok) // 2
    median = ok[mid] if len(ok) % 2 else (ok[mid - 1] + ok[mid]) / 2
    return {"typical_latency_ms": round(median), "previous_latency_ms": None, "trend": None,
            "success_rate": round(len(ok) / len(rows), 3), "samples": len(ok), "source": "probe"}
