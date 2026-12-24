"""Picture and clip models leave the catalog while the plan that pays for them is used up.

Owner's call 2026-12-23. The external source (app/ext_media.py) is a prepaid plan: when its credits
run out, or it expires, every request to its picture and clip models is refused. The first request
refused by every account we have takes that model off the catalog (`listed=0`), so nobody picks a
model that cannot answer. Then the plan is asked for a one-token chat answer: refused too, it is
empty and its other models leave as well; answered, only this model is too dear for what is left.

Back on its own (check(), run by loop()):
  * the plan answers a one-token chat request again after it had refused one: it was renewed, every
    model returns at once;
  * the plan never stopped answering chat (credits left, not enough for this model): the model is
    offered again after a pause that doubles each time it is refused soon after, up to a day.

The state is one setting; a model the owner lists or switches off by hand is left as they put it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx
from fastapi.concurrency import run_in_threadpool

from . import catalog, ext_media, monitor
from .db import Database

log = logging.getLogger("gateway.media_plan")

STATE_KEY = "media_plan_hidden"
FIRST_PAUSE, LONGEST_PAUSE = 3600, 86400
FORGET_AFTER = 86400         # refused this long after coming back: a new case, not a longer pause
CHECK_EVERY = 1800
PROBE_TIMEOUT = 30.0


def load(settings: dict) -> dict:
    try:
        state = json.loads(settings.get(STATE_KEY) or "{}")
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def _change(db: Database, change) -> dict:
    """Runs change(connection, state) and stores the state, in one transaction (several processes write it)."""
    with db.tx() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (STATE_KEY,)).fetchone()
        state = load({STATE_KEY: row["value"] if row else ""})
        change(c, state)
        c.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (STATE_KEY, json.dumps(state, sort_keys=True)))
    return state


def hide(db: Database, upstream: str, t: int | None = None) -> list[str]:
    """Takes the models drawn by `upstream` off the catalog. Returns the ids that were on it."""
    if upstream not in catalog.PLAN_MEDIA_UPSTREAMS:
        return []
    t = int(time.time()) if t is None else t
    hidden: list[str] = []

    def change(c, state):
        for r in c.execute("SELECT id FROM models WHERE provider='external' AND upstream_name=? AND enabled=1 AND listed=1",
                           (upstream,)).fetchall():
            old = state.get(r["id"]) or {}
            recent = old.get("shown") and t - int(old["shown"]) < FORGET_AFTER
            level = int(old.get("level") or 0) + 1 if recent else 0
            state[r["id"]] = {"since": t, "until": t + min(LONGEST_PAUSE, FIRST_PAUSE * 2 ** level),
                              "level": level, "told": 0}
            c.execute("UPDATE models SET listed=0 WHERE id=?", (r["id"],))
            hidden.append(r["id"])
    _change(db, change)
    for mid in hidden:
        log.warning("media plan used up: %s is off the catalog", mid)
    return hidden


def show(db: Database, ids: list[str], t: int | None = None) -> list[str]:
    """Puts hidden models back. One the owner switched off meanwhile stays as it is."""
    t = int(time.time()) if t is None else t
    shown: list[str] = []

    def change(c, state):
        for mid in ids:
            entry = state.get(mid)
            if not entry or entry.get("shown"):
                continue
            state[mid] = {"level": entry.get("level") or 0, "shown": t}
            if c.execute("SELECT 1 FROM models WHERE id=? AND enabled=1 AND listed=0", (mid,)).fetchone():
                c.execute("UPDATE models SET listed=1 WHERE id=?", (mid,))
                shown.append(mid)
    _change(db, change)
    return shown


async def _plan_answers(app, settings: dict) -> bool | None:
    """One-token chat request on each account. None: nothing to ask with, or no clear answer."""
    row = await run_in_threadpool(
        app.state.db.one, "SELECT upstream_name FROM models WHERE provider='external' AND enabled=1 "
        f"AND upstream_name NOT IN ({','.join('?' * len(catalog.EXT_MEDIA_UPSTREAMS))}) ORDER BY id LIMIT 1",
        tuple(catalog.EXT_MEDIA_UPSTREAMS))
    if not row:
        return None
    refused = False
    for account in (settings, ext_media._backup(settings)):
        if not account or not (account.get("external_base_url") and account.get("external_api_key")):
            continue
        try:
            resp = await app.state.ext_http.post(
                account["external_base_url"].rstrip("/") + "/chat/completions", headers=ext_media._headers(account),
                json={"model": row["upstream_name"], "max_tokens": 1, "messages": [{"role": "user", "content": "ok"}]},
                timeout=httpx.Timeout(PROBE_TIMEOUT, connect=10.0))
        except httpx.HTTPError:
            continue
        if resp.status_code == 200:
            return True
        refused = refused or ext_media.plan_refused(resp)
    return False if refused else None


async def check(app, t: int | None = None) -> list[str]:
    """Models that may come back come back. Returns their ids."""
    t = int(time.time()) if t is None else t
    db: Database = app.state.db
    settings = await run_in_threadpool(db.get_settings)
    away = {mid: e for mid, e in load(settings).items() if not e.get("shown")}
    if not away:
        return []
    answers = await _plan_answers(app, settings)
    if answers is False:
        for upstream in sorted(catalog.PLAN_MEDIA_UPSTREAMS):
            await run_in_threadpool(hide, db, upstream, t)

        def mark(c, state):
            for entry in state.values():
                if not entry.get("shown"):
                    entry["out"] = 1          # the whole plan is out: its first answer means it was renewed
        await run_in_threadpool(_change, db, mark)
        return []
    # Without a clear answer (no chat model to ask with, network) only the pause counts
    due = [mid for mid, e in away.items() if (answers and e.get("out")) or t >= int(e.get("until") or 0)]
    return await run_in_threadpool(show, db, due, t) if due else []


async def _untold(db: Database) -> list[str]:
    state = load({STATE_KEY: await run_in_threadpool(db.scalar, "SELECT value FROM settings WHERE key=?", (STATE_KEY,), "")})
    return [mid for mid, e in state.items() if not e.get("shown") and not e.get("told")]


async def _tell(app) -> None:
    """The owner hears once about each model that left the catalog."""
    db: Database = app.state.db
    new = await _untold(db)
    if not new:
        return

    def mark(c, state):
        for mid in new:
            if mid in state:
                state[mid]["told"] = 1
    await run_in_threadpool(_change, db, mark)
    await monitor.send_telegram(app, "Rasm/video tarifi krediti yetmadi. Katalogdan vaqtincha chiqdi: "
                                + ", ".join(sorted(new)) + ". Tarif yangilansa, o‘zi qaytadi.")


async def loop(app) -> None:
    last = 0.0
    while True:
        await asyncio.sleep(60)
        try:
            # At once when a model has just left: the others may have to follow it
            if time.monotonic() - last >= CHECK_EVERY or await _untold(app.state.db):
                last = time.monotonic()
                back = await check(app)
                await _tell(app)
                if back:
                    await monitor.send_telegram(app, "Rasm/video tarifi yana ishlayapti. Katalogga qaytdi: " + ", ".join(sorted(back)) + ".")
        except Exception:
            log.exception("error in the media plan loop")
