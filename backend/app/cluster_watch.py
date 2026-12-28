"""Cluster model monitoring, alerting and public status.

`monitor.py` only watches the ollama gateway. Cluster providers (browser-based
models) can fail on their own: if a browser hangs or a provider hits its limit,
the `model-*` model backed by it stops working, yet no alert fires because
ollama is healthy.

Every `interval` seconds this module reads the cluster status and:
  1. keeps an up/down state per upstream model in the `model_health`
     table (N consecutive failures count as an outage);
  2. sends a Telegram message when the state changes;
  3. also checks the proxy watchdog: a proxy swap or all proxies being
     down is reported as well;
  4. prepares the public status for `/portal/status` — the frontend uses it
     to show users a "temporary outage on this model" banner.

Privacy: the public status shows only `model-*` names. Upstream provider
names, ports and IPs never leave the server.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx
from typing import Any

from fastapi.concurrency import run_in_threadpool

from . import audit, model_gate, monitor
from .db import Database, now

log = logging.getLogger("cluster_watch")

# An outage is declared after this many consecutive failed checks.
# A single check can fail by chance (e.g. busy during a scan).
DOWN_THRESHOLD = 3

# Minimum pause (seconds) before the same message is sent again.
MESSAGE_COOLDOWN = 1800

DEEPSEEK_CHANNELS = ("deepseek", "deepseek-chat", "deepseek-reasoner", "deepseek-v3", "deepseek-r1")

# No repeat messages while the state is unchanged.
_state: dict[str, dict[str, Any]] = {}


# The `model_health` table lives in `schema.sql` (the app role cannot run DDL).


def _public_names(db: Database, upstream: str) -> list[str]:
    """Public model IDs backed by the given upstream provider name."""
    rows = db.all(
        "SELECT id FROM models WHERE provider='cluster' AND upstream_name IN (?,?,?,?,?) AND enabled=1 AND listed=1",
        DEEPSEEK_CHANNELS if upstream in DEEPSEEK_CHANNELS else (upstream,) * 5,
    )
    return [r["id"] for r in rows]


# Memory guard (cluster `memory_guard`) events. Automatic recoveries are written
# to the admin log under this name; these kinds require a Telegram alert.
AUTO_ADMIN = {"id": None, "email": "avto-nazorat"}
MEMORY_ALERT_KINDS = ("session_lost", "reopen_failed")
_STARTED = time.time()


def _record_memory_event(db: Database, ev: dict) -> bool:
    """Writes an automatic event to the log once. `True` means it was newly written.

    The cluster keeps events in memory and sends them again after an API restart —
    the `[#id]` marker prevents duplicate entries.
    """
    target, marker = f"instance:{int(ev['instance'])}", f"[#{int(ev['id'])}]"
    if db.one("SELECT 1 AS x FROM admin_audit WHERE target=? AND detail LIKE ?", (target, f"%{marker}")):
        return False
    audit.record(db, admin=AUTO_ADMIN, action=f"memory_{ev.get('kind') or 'event'}", target=target,
                 ok=bool(ev.get("ok")), detail=f"{str(ev.get('summary') or '')[:400]} {marker}")
    return True


async def _memory_events(app, db: Database, base: str, headers: dict) -> list[str]:
    h = _state.setdefault("_memory", {"after": 0})
    r = await app.state.cluster_http.get(f"{base}/cluster/memory", params={"after": h["after"]},
                                         headers=headers, timeout=20.0)
    if r.status_code != 200:
        return []
    messages: list[str] = []
    for ev in r.json().get("events") or []:
        h["after"] = max(h["after"], int(ev["id"]))
        if ev.get("auto"):
            is_new = await run_in_threadpool(_record_memory_event, db, ev)
        else:
            # A manual recovery was already logged by the admin route; only alert here
            is_new = ev.get("ts", 0) >= _STARTED
        if is_new and ev.get("kind") in MEMORY_ALERT_KINDS:
            messages.append(
                f"DIQQAT: instansiya #{ev.get('instance')} ({ev.get('model') or '?'}) — xotira tiklashi:\n"
                f"{ev.get('summary') or ''}\n\n"
                "Shu instansiyada avto-tiklash to'xtatildi. Ekran orqali tekshiring; sessiya joyida bo'lsa, "
                "admin paneldagi \"Tabni tiklash\" tugmasi blokni olib tashlaydi."
            )
    return messages


# Instances that need the owner (cluster `/cluster/attention`): a login, a bot check, Flow's
# first-run screens, an open dialog. One message when a problem has been seen on
# ATTENTION_CONFIRM checks in a row, one when it is gone. The state lives in the settings
# table, so a restart of the app neither repeats old alerts nor forgets what was sent.
ATTENTION_KEY = "instance_attention_state"
ATTENTION_CONFIRM = 2
# "Fixed" only after this many checks in a row without the problem (one check a minute). 2026-12-05:
# a Flow tab that needed a login lost its problem for a single check while the autofix reloaded it,
# so the owner got "kutyapti" and "Tuzaldi" in turn every 20-30 minutes all evening.
ATTENTION_FIX_CONFIRM = 5
# A problem that comes back within ATTENTION_REFLAP of its "fixed" was not fixed: it is followed
# quietly (no new alert, no second "fixed") until it has been gone for ATTENTION_QUIET_FIX checks.
# A problem that stays is reminded at most every ATTENTION_REMIND seconds.
ATTENTION_REFLAP = 6 * 3600
ATTENTION_QUIET_FIX = 60
ATTENTION_REMIND = 6 * 3600
ATTENTION_FORGET = 24 * 3600
ATTENTION_TEXT = {
    "login": "login kerak",
    "captcha": "bot tekshiruvi (o'zingiz yeching)",
    "no_chat_input": "kiritish maydoni yo'q, login chiqib ketgan bo'lishi mumkin",
    "page_broken": "sahifa ochilmayapti",
    "flow_not_onboarded": "Flow birinchi kirish ekranlari o'tilmagan",
    "flow_restricted": "Flow akkauntni cheklagan (yosh cheklovi sahifasi)",
    "flow_missing": "Flow tabi yo'q",
    "dialog": "ochiq oyna javob kutyapti",
    "down": "brauzer javob bermayapti",
    "no_tab": "sayt tabi topilmadi",
}
MODEL_LABEL = {"chatgpt": "ChatGPT", "deepseek": "DeepSeek", "qwen": "Qwen", "gemini": "Gemini",
               "flow": "Flow", "grok": "Grok", "venice": "Venice"}


def _attention_label(instance: int, item: dict) -> str:
    model = item.get("model")
    head = f"#{instance}" + (f" {MODEL_LABEL.get(model, model)}" if model else "")
    text = f"{head}: {ATTENTION_TEXT.get(item.get('code'), item.get('code'))}"
    if item.get("autofix"):
        text += f" (o'zi urindi: {item['autofix']})"
    dialog = item.get("dialog") or {}
    if dialog.get("text"):
        text += f" — «{str(dialog['text'])[:90]}»"
        if dialog.get("buttons"):
            text += f" [{', '.join(str(b) for b in dialog['buttons'][:3])}]"
    return text


def attention_diff(prev: dict, instances: list, now: int) -> tuple[list[str], list[str], dict]:
    """New and fixed problems since the last check, and the state to store.

    `prev` maps "instance:model:code" to {"n": checks in a row, "gone": checks in a row without it,
    "alerted", "sent", "label"}. A problem is fixed after ATTENTION_FIX_CONFIRM checks without it.
    A problem that came back within MESSAGE_COOLDOWN of its last alert is not sent again.
    """
    current = {}
    for it in instances or []:
        for item in it.get("items") or []:
            key = f"{int(it['instance'])}:{item.get('model') or '-'}:{item.get('code')}"
            current[key] = _attention_label(int(it["instance"]), item)
    state, new, fixed = {}, [], []
    for key, label in current.items():
        e = dict(prev.get(key) or {"n": 0, "alerted": False, "sent": 0})
        e["n"], e["label"], e["gone"] = min(int(e.get("n") or 0) + 1, 99), label, 0
        sent = int(e.get("sent") or 0)
        if e["n"] >= ATTENTION_CONFIRM and not e.get("alerted"):
            if e.get("fixed_at") and now - int(e["fixed_at"]) < ATTENTION_REFLAP:
                e["alerted"], e["quiet"] = True, True          # back soon after "fixed": a flap
            elif not sent or now - sent >= MESSAGE_COOLDOWN:
                new.append(label)
                e["alerted"], e["sent"], e["quiet"] = True, now, False
        elif e.get("alerted") and sent and now - sent >= ATTENTION_REMIND:
            new.append(label)                                   # still waiting: a rare reminder
            e["sent"] = now
        state[key] = e
    for key, e in prev.items():
        if key in current:
            continue
        gone = min(int(e.get("gone") or 0) + 1, 999)
        need = ATTENTION_QUIET_FIX if e.get("quiet") else ATTENTION_FIX_CONFIRM
        if e.get("alerted") and gone < need and now - int(e.get("sent") or 0) < ATTENTION_FORGET:
            state[key] = {**e, "gone": gone}      # a flicker: still announced, not fixed yet
            continue
        if e.get("alerted") and not e.get("quiet"):
            fixed.append(str(e.get("label") or key))
            e = {**e, "fixed_at": now}
        if e.get("sent") and now - int(e["sent"]) < ATTENTION_FORGET:
            state[key] = {**e, "n": 0, "alerted": False, "quiet": False, "gone": gone}
    return new, fixed, state


# What the cluster may clear by itself (owner's call 2026-12-03); a login, bot check or
# restriction always goes to the owner. One attempt per tab and problem every AUTOFIX_RETRY.
AUTOFIX_CODES = ("flow_not_onboarded", "dialog", "flow_missing")
AUTOFIX_KEY = "instance_autofix_state"
AUTOFIX_RETRY = 1800
# A last attempt that found a login, a bot check or a restriction is not repeated every
# AUTOFIX_RETRY: only the owner can clear those, and each attempt reloaded the tab (2026-12-06: a
# Flow tab needing a login was clicked every 30 min and the alert flapped all evening).
AUTOFIX_OWNER_REASONS = ("login", "captcha", "restricted", "sensitive_dialog", "asks_owner")
# A window nobody could name, or one without a button the rules allow, is tried again when another window
# is there. One Flow tab was tried 323 times on the same one, every half hour for a week (December 2026).
AUTOFIX_SAME_SCREEN = ("unknown_screen", "no_allowed_action", "no_effect")
# Asked in turn when the chosen model does not answer (its monthly limit was used up, found 2026-12-28)
AUTOFIX_AI_BACKUPS = ("claude-haiku-5-5", "gpt-6-luna")
AUTOFIX_OWNER_RETRY = 6 * 3600
AUTOFIX_PARALLEL = 4
AUTOFIX_REASON = {"login": "login kerak", "captcha": "bot tekshiruvi", "restricted": "akkaunt cheklangan",
                  "off_site": "sahifa boshqa saytda", "too_many_steps": "ekranlar tugamadi",
                  "unknown_screen": "ekran tanilmadi", "asks_owner": "rozilik yoki tanlov so‘rayapti",
                  "ai_unavailable": "tekshiruvchi model javob bermadi", "sensitive_dialog": "egasining tasdig‘i kerak",
                  "element_changed_or_covered": "tugma o‘zgargan yoki yopilib qolgan",
                  "timeout": "tiklash vaqti tugadi"}


def _autofix_ai(db: Database, s: dict) -> dict:
    """The model for ambiguous controls on recognized screens, as the cluster's autofix body; {} = rules only."""
    name = (s.get("autofix_model") or "").strip()
    url, key = (s.get("omni_base_url") or "").strip(), (s.get("omni_api_key") or "").strip()
    if not (name and url and key):
        return {}
    names = []
    for model in dict.fromkeys((name, *AUTOFIX_AI_BACKUPS)):
        row = db.one("SELECT upstream_name FROM models WHERE id=? AND enabled=1 AND provider='omni'", (model,))
        if row and row["upstream_name"] not in names:
            names.append(row["upstream_name"])
    return {"ai_url": url, "ai_key": key, "ai_model": names[0], "ai_backups": names[1:]} if names else {}


def _screen_words(screen: dict | None) -> str:
    """A window as one line for the admin journal, so that a new kind can be added to the rules later."""
    if not (screen or {}).get("text"):
        return ""
    buttons = ", ".join(str(b) for b in screen.get("buttons") or [])
    return f" «{str(screen['text'])[:160]}»" + (f" [{buttons[:120]}]" if buttons else "")


async def _attempt_autofix(app, db, base, headers, settings, instance, model, code):
    ok, clicks, reason, seen = False, "", "cancelled", ""
    try:
        timeout = 60 if code == "flow_missing" else 75
        async with asyncio.timeout(timeout):
            if code == "flow_missing":
                response = await app.state.cluster_http.post(
                    f"{base}/cluster/instances/{instance}/reopen-flow", headers=headers, timeout=timeout)
            else:
                ai = await run_in_threadpool(_autofix_ai, db, settings)
                response = await app.state.cluster_http.post(
                    f"{base}/cluster/instances/{instance}/autofix", headers=headers,
                    json={"model": model, **ai}, timeout=timeout)
            result = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            tabs = result.get("tabs") or []
            ok = response.status_code == 200 and bool(result.get("ok"))
            reason = "ok" if ok else next(
                (str(tab.get("reason")) for tab in tabs if not tab.get("ok")), f"http_{response.status_code}")
            seen = _screen_words(next((tab.get("screen") for tab in tabs if tab.get("screen")), None))
            clicks = " → ".join(click.get("label", "") for tab in tabs for click in tab.get("clicks") or [])
    except (TimeoutError, httpx.TimeoutException):
        ok, reason = False, "timeout"
    except Exception as exc:
        ok, reason = False, type(exc).__name__
    finally:
        await run_in_threadpool(
            audit.record, db, admin=AUTO_ADMIN, action="instance_autofix", target=f"instance:{instance}", ok=ok,
            detail=f"{model or '-'} {code}: {clicks or 'bosilmadi'} ({reason}){seen}"[:500])
    return ok, clicks, reason


class Autofix:
    """Monitoring schedules and collects attempts without waiting for a browser."""

    def __init__(self):
        self.pending: dict[str, asyncio.Task] = {}
        self.window: dict[str, str] = {}        # what each pending attempt found open

    async def close(self):
        for task in self.pending.values():
            task.cancel()
        await asyncio.gather(*self.pending.values(), return_exceptions=True)

    async def update(self, app, db, base, headers, settings, instances):
        try:
            stored = json.loads(settings.get(AUTOFIX_KEY) or "{}")
        except ValueError:
            stored = {}
        now_ts = int(time.time())
        tried = {k: v for k, v in (stored.items() if isinstance(stored, dict) else ())
                 if isinstance(v, dict) and now_ts - int(v.get("ts") or 0) < ATTENTION_FORGET}
        messages, fixed = [], set()
        for key, task in list(self.pending.items()):
            if not task.done():
                continue
            del self.pending[key]
            try:
                ok, clicks, reason = task.result()
            except Exception:
                log.exception("autofix result could not be recorded")
                ok, clicks, reason = False, "", "audit_failed"
            if ok:
                fixed.add(key)
                instance, model, code = key.split(":", 2)
                label = _attention_label(int(instance), {"model": model, "code": code})
                messages.append(f"O'zi tuzatdi: {label}" + (f" ({clicks})" if clicks else ""))
            tried[key] = {"ts": now_ts, "window": self.window.pop(key, ""), "why": "" if ok else AUTOFIX_REASON.get(reason, "o'zi tuzata olmadi"),
                          "reason": "" if ok else str(reason)}

        enabled = str(settings.get("instance_autofix", "1")).strip() == "1"
        busy = {key.split(":", 1)[0] for key in self.pending}
        start = []
        for it in instances:
            instance = int(it["instance"])
            for item in it.get("items") or []:
                model, code = item.get("model"), item.get("code")
                key = f"{instance}:{model or '-'}:{code}"
                last = tried.get(key) or {}
                if code not in AUTOFIX_CODES:
                    continue
                owner_needed = (last.get("reason") in AUTOFIX_OWNER_REASONS
                                or last.get("why") in {AUTOFIX_REASON[r] for r in AUTOFIX_OWNER_REASONS if r in AUTOFIX_REASON})
                window = str((item.get("dialog") or {}).get("text") or "")[:120]
                wait = AUTOFIX_OWNER_RETRY if owner_needed else AUTOFIX_RETRY
                if window and "window" in last:
                    if window != last["window"]:
                        wait = 0                        # another window: it gets a try of its own at once
                    elif last.get("reason") in AUTOFIX_SAME_SCREEN:
                        wait = AUTOFIX_OWNER_RETRY
                if now_ts - int(last.get("ts") or 0) < wait:
                    if last.get("why"):
                        item["autofix"] = last["why"]
                    continue
                if enabled and str(instance) not in busy and len(busy) < AUTOFIX_PARALLEL:
                    busy.add(str(instance))
                    tried[key] = {"ts": now_ts, "why": "", "window": window}
                    self.window[key] = window
                    start.append((key, instance, model, code))

        if tried != stored:
            await run_in_threadpool(db.set_setting, AUTOFIX_KEY, json.dumps(tried))
        for key, instance, model, code in start:
            self.pending[key] = asyncio.create_task(_attempt_autofix(app, db, base, headers, settings, instance, model, code))
        return messages, fixed


async def _attention_alerts(app, db: Database, base: str, headers: dict, autofix: Autofix | None = None) -> list[str]:
    r = await app.state.cluster_http.get(f"{base}/cluster/attention", headers=headers, timeout=20.0)
    if r.status_code != 200:
        return []
    s = await run_in_threadpool(db.get_settings)
    instances = r.json().get("instances") or []
    messages, auto_fixed = await autofix.update(app, db, base, headers, s, instances) if autofix else ([], set())
    pending = set(autofix.pending) if autofix else set()
    suppressed = auto_fixed | pending
    if suppressed:
        instances = [{**it, "items": [i for i in it.get("items") or []
                                      if f"{int(it['instance'])}:{i.get('model') or '-'}:{i.get('code')}"
                                      not in suppressed]} for it in instances]
    try:
        prev = json.loads(s.get(ATTENTION_KEY) or "{}")
        if not isinstance(prev, dict):
            prev = {}
    except ValueError:
        prev = {}
    active = {k: v for k, v in prev.items() if k not in pending and k not in auto_fixed}
    new, fixed, state = attention_diff(active, instances, int(time.time()))
    state.update({k: prev[k] for k in pending if k in prev})
    if state != prev:
        await run_in_threadpool(db.set_setting, ATTENTION_KEY, json.dumps(state, ensure_ascii=False))
    if new:
        messages.append("Instansiyalar sizni kutyapti:\n" + "\n".join(f"  - {x}" for x in new)
                        + "\n\nAdmin panel, Instansiyalar sahifasi: ekran orqali hal qiling. "
                          "Tizim tanilgan ekranlarni mustaqil tiklashga urinadi.")
    if fixed:
        messages.append("Tuzaldi:\n" + "\n".join(f"  - {x}" for x in fixed))
    return messages


# Distinguishes "no change" from "never seen before". Both used to be None,
# so the caller could not tell them apart and re-sent the message on every
# check (one Telegram message per minute).
UNCHANGED = object()


def _store_state(db: Database, upstream: str, state: str, detail: str | None):
    """Saves the state.

    Returns:
      `UNCHANGED`     — same state as before (no message is sent),
      `None`          — this upstream is seen for the first time,
      previous state  — a real change happened.
    """
    ts = int(time.time())
    row = db.one("SELECT state, since FROM model_health WHERE upstream=?", (upstream,))
    previous = row["state"] if row else None
    with db.tx() as c:
        if previous == state:
            c.execute("UPDATE model_health SET last_check=?, detail=? WHERE upstream=?",
                      (ts, detail, upstream))
        else:
            c.execute(
                "INSERT INTO model_health(upstream, state, since, last_check, detail) "
                "VALUES (?,?,?,?,?) ON CONFLICT(upstream) DO UPDATE SET "
                "state=excluded.state, since=excluded.since, last_check=excluded.last_check, "
                "detail=excluded.detail",
                (upstream, state, ts, ts, detail),
            )
    if previous == state:
        return UNCHANGED
    return previous


async def _check(app, autofix: Autofix | None = None) -> None:
    db: Database = app.state.db
    s = await run_in_threadpool(db.get_settings)
    base = (s.get("cluster_base_url") or "").rstrip("/")
    if not base:
        return
    # The setting stores the OpenAI path (".../v1") because the gateway appends
    # `/chat/completions` to it. The management endpoints live at the root,
    # so the `/v1` suffix is stripped.
    if base.endswith("/v1"):
        base = base[:-3]
    headers = {"User-Agent": "ai-gateway/1.0"}
    if s.get("cluster_api_key"):
        headers["Authorization"] = f"Bearer {s['cluster_api_key']}"

    try:
        r = await app.state.cluster_http.get(f"{base}/cluster/status", headers=headers, timeout=20.0)
        r.raise_for_status()
        data = r.json()
        health = data.get("health", {})
    except Exception as e:
        log.warning("could not read cluster status: %s", type(e).__name__)
        return

    # Usable tabs per upstream: a tab that becomes usable again lets a switched-off model back on
    # (app/model_gate.py). Only the tab list is read here; nothing is sent to the browsers.
    try:
        gained = await run_in_threadpool(model_gate.note_workers, db, model_gate.ready_tabs(data.get("workers")))
        if gained:
            log.info("usable tabs came back: %s", ", ".join(gained))
    except Exception as e:
        log.warning("could not note usable tabs: %s", type(e).__name__)

    by_model: dict[str, dict] = health.get("by_model", {})
    # Upstreams that need operator action (login/quota). They are counted in
    # `total` but cannot serve requests — qwen once sat in this state for 20+
    # minutes while the table said "up" and no alert went out.
    attention = {x.get("model") for x in (health.get("needs_attention") or [])}
    messages: list[str] = []

    for upstream, v in sorted(by_model.items()):
        # `available` also reports a BUSY worker as 0: a worker serving a request
        # or briefly idle is NOT "down". A real outage is the worker being gone
        # entirely (`total == 0`). Otherwise heavy load would trigger a flood
        # of false "model is down" alerts.
        total = int(v.get("total", 0))
        working = total > 0 and not (upstream in attention and int(v.get("available", 0)) == 0)
        h = _state.setdefault(upstream, {"streak": 0})
        if working:
            h["streak"] = 0
            previous = await run_in_threadpool(_store_state, db, upstream, "up", None)
            if previous == "down":
                names = await run_in_threadpool(_public_names, db, upstream)
                if names:
                    messages.append(f"Model qayta ishladi: {', '.join(names)}")
        else:
            h["streak"] += 1
            if h["streak"] < DOWN_THRESHOLD:
                continue
            previous = await run_in_threadpool(
                _store_state, db, upstream, "down", "worker yo'q" if total == 0 else "operator aralashuvi kerak")
            if previous is UNCHANGED:
                continue  # already reported — do not repeat
            names = await run_in_threadpool(_public_names, db, upstream)
            if names:
                messages.append(
                    f"Model ishlamayapti: {', '.join(names)}\n"
                    f"Sabab: provayder vaqtincha javob bermayapti"
                )

    # Self-heal — page a human only when recovery FAILED.
    # Successful automatic recovery is not reported: it is normal operation
    # and can happen several times a day.
    try:
        hr = await app.state.cluster_http.get(f"{base}/cluster/self-heal", headers=headers, timeout=20.0)
        if hr.status_code == 200:
            hd = hr.json()
            stuck = sorted(hd.get("qolga_muhtoj") or [])
            heal = _state.setdefault("_heal", {"stuck": []})
            if stuck and stuck != heal["stuck"]:
                reasons = {
                    x["instansiya"]: (x.get("oxirgi_xato") or "noma'lum")
                    for x in hd.get("instansiyalar", []) if x.get("qolga_muhtoj")
                }
                lines = "\n".join(f"  - instansiya {i}: {reasons.get(i, '')}" for i in stuck)
                messages.append(
                    "DIQQAT: instansiya o'zi tiklana olmadi — qo'lda aralashuv kerak\n"
                    f"{lines}\n\n"
                    "Ekran orqali kirib, sessiyani tekshiring (tugagan bo'lishi mumkin)."
                )
            elif not stuck and heal["stuck"]:
                messages.append("Barcha instansiyalar yana normal ishlayapti.")
            heal["stuck"] = stuck
    except Exception:
        pass

    # Memory guard: automatic recoveries go to the log, lost sessions to Telegram
    try:
        messages.extend(await _memory_events(app, db, base, headers))
    except Exception as e:
        log.warning("could not read memory events: %s", type(e).__name__)

    # Instances waiting for the owner (login, Flow first-run, open dialogs)
    try:
        messages.extend(await _attention_alerts(app, db, base, headers, autofix))
    except Exception as e:
        log.warning("could not read instance attention: %s", type(e).__name__)

    # Proxy watchdog — report a proxy swap or a complete outage
    try:
        pr = await app.state.cluster_http.get(f"{base}/cluster/proxy-health", headers=headers, timeout=20.0)
        if pr.status_code == 200:
            pd = pr.json()
            swapped = pd.get("almashtirildi") or []
            total, working = pd.get("jami", 0), pd.get("ishlayapti", 0)
            if swapped:
                messages.append(f"Proxy almashtirildi: {len(swapped)} ta instansiya")
            if total and working == 0:
                messages.append("DIQQAT: hamma proxy ishlamayapti — to'g'ridan-to'g'ri rejimga o'tildi")
    except Exception:
        pass

    # Anti-flap: a message with the same content is not repeated within `MESSAGE_COOLDOWN`.
    # When the state flaps (e.g. under heavy load) the operator must not be
    # buried in Telegram messages.
    t_now = time.time()
    last_sent = _state.setdefault("_messages", {})
    to_send = []
    for text in messages:
        if t_now - last_sent.get(text, 0) < MESSAGE_COOLDOWN:
            continue
        last_sent[text] = t_now
        to_send.append(text)

    for text in to_send:
        ok, detail = await monitor.send_telegram(app, text)
        if not ok and detail != "Telegram sozlanmagan":
            log.warning("cluster notification not sent: %s", detail)
        log.info("cluster event: %s", text.replace("\n", " | "))


# Failure based on recent requests: if at least FAULTY_MIN of the last FAULTY_COUNT requests
# within FAULTY_WINDOW seconds exist and ALL of them are server errors (5xx), the model is "down".
FAULTY_WINDOW = 15 * 60
FAULTY_COUNT = 5
FAULTY_MIN = 3


def _recently_faulty(db: Database) -> dict[str, int]:
    """{model: time of first error} — models whose latest requests were all 5xx."""
    since = now() - FAULTY_WINDOW
    rows = db.all("SELECT model, status_code, created_at FROM usage_logs WHERE created_at>=? "
                  "ORDER BY id DESC LIMIT 500", (since,))
    latest: dict[str, list] = {}
    for r in rows:
        lst = latest.setdefault(r["model"], [])
        if len(lst) < FAULTY_COUNT:
            lst.append(r)
    return {m: min(x["created_at"] for x in lst) for m, lst in latest.items()
            if len(lst) >= FAULTY_MIN and all(int(x["status_code"] or 0) >= 500 for x in lst)}


def public_status(db: Database, local_state: str | None = None) -> dict:
    """For `/portal/status/models`: the state of EVERY public model.

    Previously only the failed ones were returned, while the status page showed
    something else entirely — the local model gateway. So when a cluster model
    went down the page still said "everything works". Now every listed model
    is returned with its own state:
      - cluster models from the `model_health` table (written by cluster_watch);
      - local models from the ollama gateway state (`local_state`).
    """
    from . import capacity, catalog
    cover = capacity.cover_state(db.get_settings())
    states = {r["upstream"]: r for r in db.all(
        "SELECT upstream, state, since FROM model_health")}
    models = db.all(
        "SELECT id, provider, upstream_name FROM models "
        "WHERE enabled=1 AND listed=1 ORDER BY id")

    items: list[dict] = []
    faulty = _recently_faulty(db)
    for m in models:
        if catalog.reserved_id(m["id"]):
            continue
        if m["provider"] == "cluster":
            upstream = m["upstream_name"]
            r = states.get("deepseek" if upstream in DEEPSEEK_CHANNELS else upstream)
            state = r["state"] if r else "unknown"
            since = r["since"] if r else None
            if state == "up" and m["id"] in faulty:
                # Workers exist but the latest requests all ended in server errors —
                # showing "up" would mislead clients (once every 3.1/3.5 request returned
                # 502/503 while the catalog said health=up).
                state, since = "down", faulty[m["id"]]
            if state == "down" and cover["browser"]:
                state = "fallback"          # still answers, through the background layer
        elif m["provider"] in ("external", "omni", "pool"):
            # Ollama/Chrome health says nothing about independent HTTP providers.
            state = "down" if m["id"] in faulty else "unknown"
            since = faulty.get(m["id"])
        else:
            # Local models run through ollama: if the gateway goes down, they all do
            state = "up" if local_state == "up" else ("down" if local_state else "unknown")
            if state == "down" and cover["local"]:
                state = "fallback"          # the GPU host is down; OmniRoute answers (owner's choice)
            since = None
        items.append({"model": m["id"], "state": state, "since": since,
                      "local": m["provider"] == "local"})

    down = [{"model": x["model"], "since": x["since"]}
            for x in items if x["state"] == "down"]
    fallback = [x["model"] for x in items if x["state"] == "fallback"]
    serving = any(x["state"] in ("up", "fallback", "unknown") for x in items)
    # Public level only: which part of the system failed is never named here (see tiers.py for admins)
    level = "up" if not down and not fallback else ("degraded" if serving else "down")
    return {"items": items, "degraded": down, "fallback": fallback, "ok": not down and not fallback, "level": level}


async def loop(app, interval: float = 60.0) -> None:
    autofix = Autofix()
    try:
        await asyncio.sleep(15)
        while True:
            try:
                await _check(app, autofix)
            except Exception:
                log.exception("error in the cluster watch loop")
            await asyncio.sleep(interval)
    finally:
        await autofix.close()
