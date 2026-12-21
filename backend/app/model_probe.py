"""Hourly check of the models served by the second source and the key pool (owner's call
2026-11-29: once an hour).

Once an hour every listed, enabled model with provider `omni` or `pool` gets one tiny request,
and so do the checked reserve rows its requests fall back to (app/channels.py). How long it
took and whether it answered go to `model_probes`. Two readers:
  * the catalog, while a model has too few real requests of its own (routes_account._real_speed);
  * the public channel status page (app/channels.py), which needs a month of history.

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

from . import capacity, channels, refine
from .db import Database

log = logging.getLogger("gateway.model_probe")

INTERVAL = 3600          # once an hour, as the owner chose
FIRST_DELAY = 90         # after a restart, give the source a moment before the first round
RETRY_EVERY = 300        # how often the loop asks whether a round is due
GAP = 2.0                # seconds between two models, so a round never arrives as a burst
TIMEOUT = 60.0
# A check that failed on the way to the source is tried once more at the end of its round, this many
# seconds after the last model, and only the second answer is recorded. 2026-12-21: the office VM
# restarted at 18:49, name lookups failed now and then for some minutes, and the check of 18:53
# showed a working model as down for an hour.
RETRY_WAIT = 90.0
KEEP_SECONDS = 31 * 86400    # the channel status page shows uptime over 30 days
WINDOW = 24              # the figure is the median of the last day of checks
PROMPT = "Reply with exactly one word: ok"
# A round where every check failed says nothing about the models when the server itself had no
# internet (2026-12-01 00:15-10:10: the office link was down, the status page showed nine red
# hours on every model). Such rows are kept but marked, and the readers skip them.
LOCAL_OUTAGE = "local_outage"
INTERNET_URL = "https://www.google.com/generate_204"
# Models served by one small pool of web accounts (owner's call 2026-12-02). The six DeepSeek
# models all land on the same few DeepSeek Web accounts, whose tokens kept dying, and on
# 2026-12-02 almost all the traffic those accounts saw was this check (6 models x 24 rounds a
# day). Such a group gets one check every SPARSE_EVERY seconds, rotating through its models,
# instead of one per model every round.
SPARSE_EVERY = 6 * 3600


def sparse_group(row) -> str | None:
    """The shared web-account pool a row's upstream lands on, or None for an ordinary row.

    DeepSeek Web: an explicit `deepseek-web/` upstream, or a bare `deepseek-*` name, which OR
    binds to the same provider. `kiro/deepseek-3.2` and `maxai/...` are other pools."""
    up = (row.get("upstream_name") or "").strip().lower()
    if up.startswith("deepseek-web/") or ("/" not in up and up.startswith("deepseek-")):
        return "deepseek-web"
    return None


def targets(db: Database) -> list[dict]:
    return channels.probe_targets(db)


def _pick(db: Database, rows: list[dict], now: int | None = None) -> list[dict]:
    """This round's rows: every ordinary row, plus at most one row of each sparse group once
    SPARSE_EVERY has passed since that group's last check, taking its models in turn."""
    now = int(time.time()) if now is None else now
    out, groups = [], {}
    for r in rows:
        g = sparse_group(r)
        if g:
            groups.setdefault(g, []).append(r)
        else:
            out.append(r)
    for g, members in sorted(groups.items()):
        key = f"probe_sparse_{g}"
        last_at, _, last_i = db.scalar("SELECT value FROM settings WHERE key=?", (key,), default="").partition(":")
        if last_at.isdecimal() and now - int(last_at) < SPARSE_EVERY:
            continue
        i = (int(last_i) + 1) % len(members) if last_i.isdecimal() else 0
        out.append(members[i])
        db.set_setting(key, f"{now}:{i}")
    return out


def _source(settings: dict, provider: str) -> tuple[str, dict] | None:
    """Base URL and headers of a checked provider, or None while it is not configured."""
    if provider == "omni":
        if not capacity.omni_ready(settings):
            return None
        base, key = settings["omni_base_url"], settings["omni_api_key"]
    else:
        base, key = (settings.get("pool_base_url") or "").strip(), (settings.get("pool_api_key") or "").strip()
        if not base or not key:
            return None
    return base.rstrip("/"), {"Authorization": f"Bearer {key}", "User-Agent": refine.USER_AGENT}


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


async def _check(app, row: dict, base: str, headers: dict) -> tuple[bool, int | None, str | None]:
    """One tiny request to a model: whether it answered, how long it took, and what went wrong."""
    started = time.monotonic()
    try:
        r = await app.state.ext_http.post(
            base + "/chat/completions", headers=headers, timeout=TIMEOUT,
            json={"model": row["upstream_name"], "max_tokens": 16, "stream": False,
                  "messages": [{"role": "user", "content": PROMPT}]})
        if r.status_code != 200:
            return False, None, f"HTTP {r.status_code}"
        if not (r.json().get("choices") or [{}])[0].get("message"):
            return False, None, "empty answer"
    except Exception as e:  # a check must never take the loop down
        return False, None, type(e).__name__
    return True, round((time.monotonic() - started) * 1000), None


def _worth_retrying(error: str | None) -> bool:
    """A 4xx (no quota, bad key, unknown model) says the same a minute later; the rest may pass."""
    return not (error or "").startswith("HTTP 4")


async def probe_once(app) -> int:
    """One round over every target. Returns how many models were checked."""
    db = app.state.db
    settings = await run_in_threadpool(db.get_settings)
    sources = {p: _source(settings, p) for p in ("omni", "pool")}
    rows = [r for r in await run_in_threadpool(targets, db) if sources.get(r["provider"])]
    if not rows or not await run_in_threadpool(_start_round, db):
        return 0
    rows = await run_in_threadpool(_pick, db, rows)
    if not rows:
        return 0
    round_start = int(time.time())
    failed, again = 0, []
    for i, row in enumerate(rows):
        if i:
            await asyncio.sleep(GAP)
        ok, latency, error = await _check(app, row, *sources[row["provider"]])
        if not ok and _worth_retrying(error):
            again.append(row)
            continue
        failed += not ok
        await run_in_threadpool(record, db, row["id"], ok, latency, error)
    for i, row in enumerate(again):
        await asyncio.sleep(GAP if i else RETRY_WAIT)
        ok, latency, error = await _check(app, row, *sources[row["provider"]])
        failed += not ok
        await run_in_threadpool(record, db, row["id"], ok, latency, error)
    if len(rows) >= 3 and failed == len(rows) and not await _internet_up(app):
        await run_in_threadpool(_mark_local_outage, db, [r["id"] for r in rows], round_start)
        log.warning("model speed check: every check failed and the server has no internet — not counted")
    return len(rows)


async def _internet_up(app) -> bool:
    try:
        r = await app.state.ext_http.get(INTERNET_URL, timeout=10.0)
        return r.status_code < 500
    except Exception:
        return False


def _mark_local_outage(db: Database, model_ids: list[str], since: int) -> None:
    marks = ",".join("?" for _ in model_ids)
    with db.tx() as c:
        c.execute(f"UPDATE model_probes SET error=? WHERE ok=0 AND ts >= ? AND model IN ({marks})",
                  (LOCAL_OUTAGE, since, *model_ids))


async def loop(app) -> None:
    await asyncio.sleep(FIRST_DELAY)
    while True:
        try:
            n = await probe_once(app)
            if n:
                log.info("model speed check: %d models", n)
        except Exception as e:
            log.warning("model speed check: %s", type(e).__name__)
        # Wake often and let _start_round decide: sleeping a full INTERVAL after a restart
        # skipped the round that fell due meanwhile and left a gap in the status history.
        await asyncio.sleep(RETRY_EVERY)


def speed(db: Database, model_id: str) -> dict | None:
    """The catalog's speed fields from the last day of checks, or None without a successful one."""
    rows = db.all("SELECT ok, latency_ms FROM model_probes WHERE model=? AND COALESCE(error, '') <> ?"
                  " ORDER BY ts DESC LIMIT ?", (model_id, LOCAL_OUTAGE, WINDOW))
    ok = sorted(r["latency_ms"] for r in rows if r["ok"] and r["latency_ms"] is not None)
    if not ok:
        return None
    mid = len(ok) // 2
    median = ok[mid] if len(ok) % 2 else (ok[mid - 1] + ok[mid]) / 2
    return {"typical_latency_ms": round(median), "previous_latency_ms": None, "trend": None,
            "success_rate": round(len(ok) / len(rows), 3), "samples": len(ok), "source": "probe"}
