"""Support chat: a signed-in user writes to the administrators, an administrator answers.

Every account has at most one conversation (support_threads, keyed by the user). Messages are
plain text. The pages poll for new messages (`after=<last id>`), the same way the rest of the
console refreshes, so no long-lived connection is kept per open chat.

Read state is one number per side: the id of the newest message from the other side that the
reader has seen. Opening the conversation (a GET without `before`) moves it forward.

A new message from a user also goes to the owner's Telegram through the alert bot that the
monitor uses (monitor.send_telegram). At most one Telegram message per conversation per
TG_QUIET seconds, so a user typing several short lines does not flood the chat.

An administrator's reply also reaches a user who signed in with Telegram, as a message from the
login bot (the bot the user authorised in the login widget, which asks for permission to write).
At most one per conversation per USER_TG_QUIET seconds. Telegram refuses when the user never
allowed the bot to write or blocked it; that is logged and nothing else happens.

Spam limits: the text is at most BODY_MAX characters; a user may send USER_PER_MINUTE messages
a minute and USER_PER_HOUR an hour (counted in the database, so a restart does not reset
them), and one IP address IP_PER_MINUTE a minute across accounts.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .common import ApiError, client_ip, csrf_guard, get_db, require_admin, require_user
from .db import Database, now
from .ratelimit import SlidingWindow

log = logging.getLogger("support")

BODY_MAX = 2000
PAGE = 100
USER_PER_MINUTE = 6
USER_PER_HOUR = 60
IP_PER_MINUTE = 20
TG_QUIET = 120
TG_PREVIEW = 600
USER_TG_QUIET = 60
TELEGRAM_API = "https://api.telegram.org"
INBOX_LIMIT = 200

router = APIRouter(prefix="/portal/account", dependencies=[Depends(csrf_guard)], tags=["account"])
admin_router = APIRouter(prefix="/portal/admin", dependencies=[Depends(csrf_guard), Depends(require_admin)],
                         tags=["admin"])


class MessageIn(BaseModel):
    # the length is checked after trimming, with a clearer error than pydantic's
    body: str = Field(max_length=BODY_MAX * 2)


def message_out(row) -> dict:
    return {"id": row["id"], "from": row["sender"], "body": row["body"], "created_at": row["created_at"]}


def _clean(text: str) -> str:
    body = text.replace("\r\n", "\n").strip()
    if not body:
        raise ApiError(400, "message_empty", "Xabar bo'sh.", en="The message is empty.")
    if len(body) > BODY_MAX:
        raise ApiError(400, "message_too_long", f"Xabar {BODY_MAX} belgidan oshmasin.",
                       en=f"The message must not exceed {BODY_MAX} characters.")
    return body


def _page(db: Database, uid: int, before: int | None, after: int | None) -> dict:
    """Newest PAGE messages (or those older than `before`, or every one newer than `after`)."""
    if after is not None:
        rows = db.all("SELECT * FROM support_messages WHERE user_id=? AND id>? ORDER BY id LIMIT 500", (uid, after))
        return {"messages": [message_out(r) for r in rows]}
    cond, args = ("AND id<?", (uid, before, PAGE + 1)) if before else ("", (uid, PAGE + 1))
    rows = db.all(f"SELECT * FROM support_messages WHERE user_id=? {cond} ORDER BY id DESC LIMIT ?", args)
    return {"messages": [message_out(r) for r in reversed(rows[:PAGE])], "has_more": len(rows) > PAGE}


def _mark_read(db: Database, uid: int, side: str) -> None:
    """`side` ('user' or 'admin') has seen every message the other side sent."""
    other = "admin" if side == "user" else "user"
    col = f"{side}_read_id"
    with db.tx() as c:
        c.execute(f"UPDATE support_threads SET {col} = GREATEST({col}, COALESCE((SELECT MAX(id) FROM support_messages"
                  " WHERE user_id=? AND sender=?), 0)) WHERE user_id=?", (uid, other, uid))


def _add(db: Database, uid: int, sender: str, body: str, admin_id: int | None = None) -> dict:
    ts = now()
    with db.tx() as c:
        c.execute("INSERT INTO support_threads(user_id, last_at, last_from, created_at) VALUES (?,?,?,?)"
                  " ON CONFLICT (user_id) DO UPDATE SET last_at=EXCLUDED.last_at, last_from=EXCLUDED.last_from",
                  (uid, ts, sender, ts))
        mid = c.execute("INSERT INTO support_messages(user_id, sender, admin_id, body, created_at) VALUES (?,?,?,?,?)",
                        (uid, sender, admin_id, body, ts)).lastrowid
        # whoever writes has read everything before their own message
        c.execute(f"UPDATE support_threads SET {sender}_read_id = GREATEST({sender}_read_id, ?) WHERE user_id=?",
                  (mid, uid))
    return {"id": mid, "from": sender, "body": body, "created_at": ts}


def _seen(db: Database, uid: int, by: str) -> int:
    """The newest message id `by` ('user' or 'admin') has seen: the other side's read ticks."""
    return db.scalar(f"SELECT {by}_read_id FROM support_threads WHERE user_id=?", (uid,), default=0) or 0


def user_unread(db: Database, uid: int) -> int:
    return db.scalar("SELECT COUNT(*) FROM support_messages m JOIN support_threads t ON t.user_id = m.user_id"
                     " WHERE m.user_id=? AND m.sender='admin' AND m.id > t.user_read_id", (uid,), default=0) or 0


# --- the user ------------------------------------------------------------------------------------------------------
@router.get("/support")
def user_chat(user=Depends(require_user), db: Database = Depends(get_db),
              before: int | None = Query(default=None, ge=1), after: int | None = Query(default=None, ge=0)):
    out = _page(db, user["id"], before, after)
    if before is None:
        _mark_read(db, user["id"], "user")
    return {**out, "unread": user_unread(db, user["id"]), "seen_upto": _seen(db, user["id"], "admin")}


PREVIEW = 140


@router.get("/support/unread")
def user_unread_count(user=Depends(require_user), db: Database = Depends(get_db)):
    """The badge count and the newest unread reply, for the console's alert."""
    row = db.one("SELECT m.id, m.body FROM support_messages m JOIN support_threads t ON t.user_id = m.user_id"
                 " WHERE m.user_id=? AND m.sender='admin' AND m.id > t.user_read_id ORDER BY m.id DESC LIMIT 1",
                 (user["id"],))
    last = {"id": row["id"], "body": row["body"][:PREVIEW]} if row else None
    return {"unread": user_unread(db, user["id"]), "last": last}


def _check_limits(request: Request, db: Database, uid: int) -> None:
    ts = now()
    sent = db.one("SELECT COUNT(*) FILTER (WHERE created_at > ?) AS minute, COUNT(*) AS hour FROM support_messages"
                  " WHERE user_id=? AND sender='user' AND created_at > ?", (ts - 60, uid, ts - 3600))
    if sent["minute"] >= USER_PER_MINUTE or sent["hour"] >= USER_PER_HOUR:
        wait = 60 if sent["minute"] >= USER_PER_MINUTE else 600
        raise ApiError(429, "support_rate_limited", "Juda ko'p xabar. Birozdan keyin yozing.",
                       "rate_limit_error", headers={"Retry-After": str(wait)},
                       en="Too many messages. Please write again a little later.")
    limiter: SlidingWindow = request.app.state.support_ip
    ok, retry = limiter.allow(client_ip(request), IP_PER_MINUTE)
    if not ok:
        raise ApiError(429, "support_rate_limited", "Juda ko'p xabar. Birozdan keyin yozing.",
                       "rate_limit_error", headers={"Retry-After": str(retry)},
                       en="Too many messages. Please write again a little later.")


@router.post("/support")
def user_send(body: MessageIn, request: Request, tasks: BackgroundTasks, user=Depends(require_user),
              db: Database = Depends(get_db)):
    text = _clean(body.body)
    _check_limits(request, db, user["id"])
    msg = _add(db, user["id"], "user", text)
    tasks.add_task(notify_owner, request.app, user["id"], msg["id"])
    return {"message": msg, "unread": user_unread(db, user["id"])}


async def notify_owner(app, uid: int, mid: int) -> None:
    """Tells the owner's Telegram about a new message, unless this conversation was announced
    less than TG_QUIET seconds ago. Never raises: the message is already saved."""
    from . import monitor, oauth

    db: Database = app.state.db
    ts = now()
    try:
        def claim():
            with db.tx() as c:
                return c.execute("UPDATE support_threads SET tg_notified_at=? WHERE user_id=? AND tg_notified_at <= ?",
                                 (ts, uid, ts - TG_QUIET)).rowcount

        if not await run_in_threadpool(claim):
            return
        row = await run_in_threadpool(db.one, "SELECT u.name, u.email, m.body FROM support_messages m"
                                              " JOIN users u ON u.id = m.user_id WHERE m.id=?", (mid,))
        if row is None:
            return
        base = oauth.site_url(await run_in_threadpool(db.get_settings))
        preview = row["body"] if len(row["body"]) <= TG_PREVIEW else row["body"][:TG_PREVIEW] + "…"
        who = f"{row['name']} <{row['email']}>" if row["name"] else row["email"]
        text = f"Yordam chatida yangi xabar\n{who}\n\n{preview}"
        if base:
            text += f"\n\n{base}/app/admin/support?u={uid}"
        ok, detail = await monitor.send_telegram(app, text)
        if not ok and detail != "Telegram sozlanmagan":
            log.warning("support message not announced: %s", detail)
    except Exception as e:  # noqa: BLE001 - a failed alert must not surface anywhere else
        log.warning("support announce failed: %s", type(e).__name__)


# --- the admin -----------------------------------------------------------------------------------------------------
INBOX = """
SELECT t.user_id, t.last_at, t.last_from, u.name, u.email,
  (SELECT COUNT(*) FROM support_messages m WHERE m.user_id = t.user_id AND m.sender = 'user'
     AND m.id > t.admin_read_id) AS unread,
  (SELECT m.body FROM support_messages m WHERE m.user_id = t.user_id ORDER BY m.id DESC LIMIT 1) AS last_text
FROM support_threads t JOIN users u ON u.id = t.user_id
"""


def inbox_item(row) -> dict:
    text = row["last_text"] or ""
    return {"user": {"id": row["user_id"], "name": row["name"], "email": row["email"]},
            "last_at": row["last_at"], "last_from": row["last_from"], "unread": row["unread"] or 0,
            "last_text": text[:160]}


def admin_unread(db: Database) -> dict:
    r = db.one("SELECT COUNT(*) AS n, COUNT(DISTINCT m.user_id) AS threads FROM support_messages m"
               " JOIN support_threads t ON t.user_id = m.user_id WHERE m.sender='user' AND m.id > t.admin_read_id")
    return {"unread": r["n"] or 0, "threads": r["threads"] or 0}


@admin_router.get("/support")
def admin_inbox(db: Database = Depends(get_db), q: str = Query(default="", max_length=100)):
    args: tuple = ()
    where = ""
    if q.strip():
        where = " WHERE lower(u.email) LIKE ? OR lower(COALESCE(u.name,'')) LIKE ?"
        like = "%" + q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        args = (like, like)
    rows = db.all(INBOX + where + f" ORDER BY t.last_at DESC, t.user_id DESC LIMIT {INBOX_LIMIT}", args)
    return {"items": [inbox_item(r) for r in rows], **admin_unread(db)}


@admin_router.get("/support/unread")
def admin_unread_count(db: Database = Depends(get_db)):
    """The badge count and the newest unread user message, for the console's alert."""
    row = db.one("SELECT m.id, m.user_id, m.body, u.name, u.email FROM support_messages m"
                 " JOIN support_threads t ON t.user_id = m.user_id JOIN users u ON u.id = m.user_id"
                 " WHERE m.sender='user' AND m.id > t.admin_read_id ORDER BY m.id DESC LIMIT 1")
    last = ({"id": row["id"], "user_id": row["user_id"], "name": row["name"] or row["email"],
             "body": row["body"][:PREVIEW]} if row else None)
    return {**admin_unread(db), "last": last}


def _user_card(db: Database, uid: int) -> dict:
    row = db.one("SELECT u.id, u.name, u.email, u.role, u.status, u.created_at, w.balance FROM users u"
                 " LEFT JOIN wallets w ON w.user_id = u.id WHERE u.id=?", (uid,))
    if row is None:
        raise ApiError(404, "not_found", "Foydalanuvchi topilmadi.", en="User not found.")
    return {"id": row["id"], "name": row["name"], "email": row["email"], "role": row["role"],
            "status": row["status"], "created_at": row["created_at"], "balance": row["balance"] or 0}


@admin_router.get("/support/{uid}")
def admin_chat(uid: int, db: Database = Depends(get_db),
               before: int | None = Query(default=None, ge=1), after: int | None = Query(default=None, ge=0)):
    card = _user_card(db, uid)
    out = _page(db, uid, before, after)
    if before is None:
        _mark_read(db, uid, "admin")
    return {**out, "user": card, "seen_upto": _seen(db, uid, "user"), **admin_unread(db)}


@admin_router.post("/support/{uid}")
def admin_send(uid: int, body: MessageIn, request: Request, tasks: BackgroundTasks, admin=Depends(require_admin),
               db: Database = Depends(get_db)):
    text = _clean(body.body)
    _user_card(db, uid)
    msg = _add(db, uid, "admin", text, admin_id=admin["id"])
    tasks.add_task(notify_user, request.app, uid, msg["id"])
    return {"message": msg}


def login_bot_token(settings: dict) -> str:
    """The bot of the Telegram login widget (oauth.telegram_token without the on/off switch: a user
    who signed in while the button was on still hears from the same bot)."""
    return ((settings.get("telegram_login_token") or "").strip()
            or (settings.get("alert_telegram_token") or "").strip())


async def bot_send(app, token: str, chat_id: str, text: str) -> bool:
    """sendMessage through `token`. False on any failure; the token never reaches the log."""
    try:
        r = await app.state.notify_http.post(f"{TELEGRAM_API}/bot{token}/sendMessage",
                                             json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True})
    except Exception as e:  # the exception text contains the URL, i.e. the token
        log.warning("support reply not delivered to Telegram: %s", type(e).__name__)
        return False
    if r.status_code != 200:
        try:
            why = str(r.json().get("description", ""))[:120]
        except ValueError:
            why = ""
        # 403: the user never allowed the bot to write, or blocked it
        log.info("support reply not delivered to Telegram: HTTP %s %s", r.status_code, why)
        return False
    return True


async def notify_user(app, uid: int, mid: int) -> None:
    """Tells a user who signed in with Telegram that support answered. Never raises."""
    from . import oauth

    db: Database = app.state.db
    ts = now()
    try:
        row = await run_in_threadpool(db.one, "SELECT u.telegram_id, m.body FROM support_messages m"
                                              " JOIN users u ON u.id = m.user_id WHERE m.id=?", (mid,))
        if row is None or not (row["telegram_id"] or "").strip():
            return
        settings = await run_in_threadpool(db.get_settings)
        token = login_bot_token(settings)
        if not token:
            return

        def claim():
            with db.tx() as c:
                return c.execute("UPDATE support_threads SET tg_user_notified_at=? WHERE user_id=?"
                                 " AND tg_user_notified_at <= ?", (ts, uid, ts - USER_TG_QUIET)).rowcount

        if not await run_in_threadpool(claim):
            return
        preview = row["body"] if len(row["body"]) <= TG_PREVIEW else row["body"][:TG_PREVIEW] + "…"
        text = f"Yordam xizmatidan javob / Ответ службы поддержки:\n\n{preview}"
        base = oauth.site_url(settings)
        if base:
            text += f"\n\n{base}/app/support"
        await bot_send(app, token, row["telegram_id"].strip(), text)
    except Exception as e:  # noqa: BLE001 - the reply is already saved
        log.warning("support reply announce failed: %s", type(e).__name__)
