"""Watches the owner's Gemini web accounts that stand behind the key pool (2026-12-08).

Each account is a gemini-web2api container signed in with the owner's exported cookies. It keeps
its own cookies fresh, but Google can still end the session (password change, sign-out, a
security check). The pool reads every account's status and shows it on its /health page; this
loop reads that page and tells the owner on Telegram when an account stops working (its cookies
must be exported again) and when it works again. Two failed checks in a row count as down, so a
single blip sends nothing. The state survives restarts (setting `gemini_web_state`), so a
restart does not repeat an alert.

Nothing here sends a request to Google: the pool's watcher only asks each container about itself.
"""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi.concurrency import run_in_threadpool

from . import monitor
from .db import Database

log = logging.getLogger("gateway.gemini_web_watch")

CHECK_EVERY = 300
BAD_CHECKS = 2
STATE_KEY = "gemini_web_state"

EXPORT_HOWTO = ("Cookie'ni qayta eksport qiling: Incognito oynada gemini.google.com ga kiring, "
                "Cookie-Editor → Export → JSON, oynani chiqmasdan yoping.")


def diff(prev: dict, accounts: list, threshold: int = BAD_CHECKS) -> tuple[list[str], dict]:
    """(messages to send, new state) from the previous state and the pool's account list."""
    state: dict = {}
    messages: list[str] = []
    for a in accounts:
        try:
            n = str(int(a["account"]))
        except (KeyError, TypeError, ValueError):
            continue
        p = prev.get(n)
        p = p if isinstance(p, dict) else {}
        bad, down = int(p.get("bad", 0)), bool(p.get("down", False))
        if a.get("ok") is None:                  # not checked yet since the pool started
            state[n] = {"bad": bad, "down": down}
            continue
        if a.get("ok") is True:
            if down:
                messages.append(f"Gemini akkaunt #{n} yana ishlayapti.")
            state[n] = {"bad": 0, "down": False}
            continue
        bad += 1
        if bad >= threshold and not down:
            down = True
            if a.get("session_dead"):
                messages.append(f"DIQQAT: Gemini akkaunt #{n} sessiyasi tugadi, Google cookie'ni qabul qilmayapti.\n"
                                f"{EXPORT_HOWTO}")
            else:
                reason = str(a.get("error") or "javob bermayapti")[:160]
                messages.append(f"DIQQAT: Gemini akkaunt #{n} ishlamayapti: {reason}")
        state[n] = {"bad": bad, "down": down}
    return messages, state


def _health_url(settings: dict) -> str | None:
    base = (settings.get("pool_base_url") or "").strip().rstrip("/")
    if not base:
        return None
    if base.endswith("/v1"):
        base = base[:-3]
    return base + "/health"


async def check_once(app) -> list[str]:
    db: Database = app.state.db
    s = await run_in_threadpool(db.get_settings)
    url = _health_url(s)
    if not url:
        return []
    try:
        r = await app.state.ext_http.get(url, timeout=15.0)
        accounts = (r.json().get("web_accounts") or []) if r.status_code == 200 else []
    except Exception as e:
        log.warning("could not read the pool status: %s", type(e).__name__)
        return []
    if not accounts:
        return []
    try:
        prev = json.loads(s.get(STATE_KEY) or "{}")
        if not isinstance(prev, dict):
            prev = {}
    except ValueError:
        prev = {}
    messages, state = diff(prev, accounts)
    if state != prev:
        await run_in_threadpool(db.set_setting, STATE_KEY, json.dumps(state))
    for text in messages:
        ok, detail = await monitor.send_telegram(app, text)
        if not ok and detail != "Telegram sozlanmagan":
            log.warning("gemini web alert not sent: %s", detail)
        log.info("gemini web: %s", text.replace("\n", " | "))
    return messages


async def loop(app) -> None:
    await asyncio.sleep(60)
    while True:
        try:
            await check_once(app)
        except Exception:
            log.exception("error in the gemini web watch loop")
        await asyncio.sleep(CHECK_EVERY)
