"""Telegram alert when a signed-in web account in the background router (OR) loses its session
(2026-12-08, owner's call).

OR tests every connection about every two hours and writes the result to its call log, but its
own `testStatus` stays "active" even when the test answered 401: on 2026-12-08 all five Kimi Web
accounts, both active DeepSeek Web accounts and both Gemini Web accounts had expired sessions
while the dashboard showed them green. So this reads the call log, not the status flag.

Every CHECK_EVERY seconds, with the `manage` key (or_status.py):
  * /api/providers                          -> the active `*-web` connections and their names;
  * /api/usage/call-logs?provider=<p>       -> each connection's latest calls (tests and traffic).
A connection whose latest call was refused for auth (401/403), and either the call before it too
or the error says the session expired, counts as signed out. Any later success counts as back.
One message lists every account that went down in a round; recoveries get one more. The state
lives in setting `or_web_state`, so a restart repeats nothing. Raw errors are never sent.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

from fastapi.concurrency import run_in_threadpool

from . import monitor, or_status
from .db import Database

log = logging.getLogger("gateway.or_web_watch")

CHECK_EVERY = 600
STATE_KEY = "or_web_state"
AUTH_FAILED = (401, 403)
_EXPIRED = re.compile(r"expired|invalid|re-?login|log ?in again|sign ?in|unauthori", re.I)


def connection_state(calls: list) -> str | None:
    """'down', 'up' or None (nothing to go by) from a connection's calls, newest first."""
    if not calls:
        return None
    first = calls[0]
    status = int(first.get("status") or 0)
    if 200 <= status < 300:
        return "up"
    if status in AUTH_FAILED:
        second = int(calls[1].get("status") or 0) if len(calls) > 1 else 0
        if second in AUTH_FAILED or _EXPIRED.search(str(first.get("error") or "")):
            return "down"
    return None                                   # 429 / 5xx / one odd 401: not about the session


def diff(prev: dict, current: dict, labels: dict) -> tuple[list[str], dict]:
    """(messages, new state). `current` is {connection id: 'up' | 'down' | None}."""
    state, went_down, came_back = {}, [], []
    for cid, now_state in current.items():
        was_down = bool((prev.get(cid) or {}).get("down")) if isinstance(prev.get(cid), dict) else False
        if now_state is None:
            state[cid] = {"down": was_down}
            continue
        down = now_state == "down"
        if down and not was_down:
            went_down.append(labels.get(cid, cid[:8]))
        elif not down and was_down:
            came_back.append(labels.get(cid, cid[:8]))
        state[cid] = {"down": down}
    messages = []
    if went_down:
        messages.append("DIQQAT: OmniRoute web akkauntlarining sessiyasi tugagan, qayta kirish kerak:\n"
                        + "\n".join(f"• {x}" for x in sorted(went_down))
                        + "\n\nOmniRoute panelida shu akkauntlarga qayta login qiling.")
    if came_back:
        messages.append("OmniRoute web akkauntlari yana ishlayapti:\n" + "\n".join(f"• {x}" for x in sorted(came_back)))
    return messages, state


def _label(conn: dict) -> str:
    provider = str(conn.get("provider") or "?")
    name = or_status._short_error(conn.get("name") or "")[:60]       # strips anything token-like
    return f"{provider}: {name}" if name and name.lower() != provider else provider


async def check_once(app) -> list[str]:
    db: Database = app.state.db
    s = await run_in_threadpool(db.get_settings)
    key = (s.get("omni_manage_key") or "").strip()
    base = or_status._admin_base(s)
    if not key or not base:
        return []
    headers = {"Authorization": f"Bearer {key}"}
    try:
        r = await app.state.ext_http.get(base + "/api/providers", headers=headers, timeout=15.0)
        if r.status_code != 200:
            return []
        body = r.json()
        conns = body.get("connections") if isinstance(body, dict) else body
    except Exception as e:
        log.warning("could not read OR connections: %s", type(e).__name__)
        return []
    web = [c for c in conns or [] if isinstance(c, dict) and str(c.get("provider") or "").endswith("-web")
           and c.get("isActive") in (True, 1) and c.get("id")]
    if not web:
        return []
    labels = {str(c["id"]): _label(c) for c in web}
    by_conn: dict[str, list] = {cid: [] for cid in labels}
    for provider in sorted({str(c["provider"]) for c in web}):
        try:
            r = await app.state.ext_http.get(base + "/api/usage/call-logs", headers=headers, timeout=20.0,
                                             params={"provider": provider, "limit": 60})
            calls = r.json() if r.status_code == 200 else []
        except Exception as e:
            log.warning("could not read OR call log for %s: %s", provider, type(e).__name__)
            continue
        for call in calls if isinstance(calls, list) else []:
            cid = str(call.get("connectionId") or "")
            if cid in by_conn:
                by_conn[cid].append(call)
    current = {cid: connection_state(sorted(calls, key=lambda c: str(c.get("timestamp") or ""), reverse=True))
               for cid, calls in by_conn.items()}
    try:
        prev = json.loads(s.get(STATE_KEY) or "{}")
        if not isinstance(prev, dict):
            prev = {}
    except ValueError:
        prev = {}
    messages, state = diff(prev, current, labels)
    if state != prev:
        await run_in_threadpool(db.set_setting, STATE_KEY, json.dumps(state))
    for text in messages:
        ok, detail = await monitor.send_telegram(app, text)
        if not ok and detail != "Telegram sozlanmagan":
            log.warning("OR web alert not sent: %s", detail)
        log.info("OR web: %s", text.replace("\n", " | "))
    return messages


async def loop(app) -> None:
    await asyncio.sleep(90)
    while True:
        try:
            await check_once(app)
        except Exception:
            log.exception("error in the OR web watch loop")
        await asyncio.sleep(CHECK_EVERY)
