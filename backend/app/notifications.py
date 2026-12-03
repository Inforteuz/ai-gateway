"""Notifications from the admin to users: a new model, news, a price change.

The admin writes the title and the text in the three interface languages (any of them may
be left empty; the page falls back to another one) and sends it either to everyone or to
chosen accounts. A notification for everyone reaches the accounts that existed when it was
sent, so a new account does not start with a pile of old news. Each user marks their own
notifications as read; deleting a notification removes it, and its read marks, for everyone.

Only the site shows them for now. Telegram or email delivery is not part of this module.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from . import audit
from .common import ApiError, client_ip, csrf_guard, get_db, require_admin, require_user
from .db import Database, now

LANGS = ("ru", "uz", "en")
KINDS = ("new_model", "news", "price_change")
TITLE_MAX = 140
BODY_MAX = 2000
USER_LIST_LIMIT = 50
MAX_TARGETS = 500

router = APIRouter(prefix="/portal/account", dependencies=[Depends(csrf_guard)], tags=["account"])
admin_router = APIRouter(prefix="/portal/admin", dependencies=[Depends(csrf_guard), Depends(require_admin)],
                         tags=["admin"])


class Texts(BaseModel):
    ru: str = Field(default="", max_length=BODY_MAX)
    uz: str = Field(default="", max_length=BODY_MAX)
    en: str = Field(default="", max_length=BODY_MAX)


class NotificationIn(BaseModel):
    kind: str = Field(pattern="^(new_model|news|price_change)$")
    title: Texts
    body: Texts = Field(default_factory=Texts)
    audience: str = Field(default="all", pattern="^(all|users)$")
    emails: list[str] = Field(default_factory=list, max_length=MAX_TARGETS)


class ReadIn(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=500)
    all: bool = False


def _texts(row, prefix: str) -> dict:
    return {lang: row[f"{prefix}_{lang}"] for lang in LANGS}


def notification_out(row) -> dict:
    return {"id": row["id"], "kind": row["kind"], "title": _texts(row, "title"), "body": _texts(row, "body"),
            "created_at": row["created_at"]}


# What one user may see. :uid is the reader, :since is when their account was created.
VISIBLE = """(
  (n.audience = 'all' AND n.created_at >= :since)
  OR (n.audience = 'users' AND EXISTS (SELECT 1 FROM notification_targets t
                                       WHERE t.notification_id = n.id AND t.user_id = :uid))
)"""


def _reader(db: Database, user: dict) -> dict:
    since = db.scalar("SELECT created_at FROM users WHERE id=?", (user["id"],), default=0)
    return {"uid": user["id"], "since": since or 0}


def unread_count(db: Database, user: dict) -> int:
    return db.scalar(
        "SELECT COUNT(*) FROM notifications n WHERE " + VISIBLE +
        " AND NOT EXISTS (SELECT 1 FROM notification_reads r WHERE r.notification_id = n.id AND r.user_id = :uid)",
        _reader(db, user), default=0) or 0


# --- the reader ----------------------------------------------------------------------------------------------------
@router.get("/notifications")
def list_notifications(user=Depends(require_user), db: Database = Depends(get_db),
                       before: str | None = Query(default=None, pattern=r"^[0-9]{1,18}:[0-9]{1,18}$")):
    args = {**_reader(db, user), "limit": USER_LIST_LIMIT + 1}
    boundary = ""
    if before:
        args["before_at"], args["before_id"] = (int(part) for part in before.split(":"))
        boundary = " AND (n.created_at, n.id) < (:before_at, :before_id)"
    rows = db.all(
        "SELECT n.*, EXISTS (SELECT 1 FROM notification_reads r WHERE r.notification_id = n.id"
        " AND r.user_id = :uid) AS is_read FROM notifications n WHERE " + VISIBLE + boundary +
        " ORDER BY n.created_at DESC, n.id DESC LIMIT :limit", args)
    page = rows[:USER_LIST_LIMIT]
    items = [{**notification_out(r), "read": bool(r["is_read"])} for r in page]
    result = {"items": items, "unread": unread_count(db, user)}
    if len(rows) > USER_LIST_LIMIT:
        result["next_cursor"] = f"{page[-1]['created_at']}:{page[-1]['id']}"
    return result


@router.get("/notifications/unread")
def get_unread(user=Depends(require_user), db: Database = Depends(get_db)):
    return {"unread": unread_count(db, user)}


@router.post("/notifications/read")
def mark_read(body: ReadIn, user=Depends(require_user), db: Database = Depends(get_db)):
    """Marks the given notifications (or, with `all`, every visible one) as read. Ids the
    user cannot see are skipped silently."""
    args = {**_reader(db, user), "ts": now(), "ids": list(set(body.ids))}
    if body.all or args["ids"]:
        only = "" if body.all else " AND n.id = ANY(:ids)"
        with db.tx() as c:
            c.execute("INSERT INTO notification_reads(notification_id, user_id, read_at)"
                      " SELECT n.id, :uid, :ts FROM notifications n WHERE " + VISIBLE + only +
                      " ON CONFLICT (notification_id, user_id) DO NOTHING", args)
    return {"unread": unread_count(db, user)}


# --- the admin -----------------------------------------------------------------------------------------------------
def _clean(body: NotificationIn) -> tuple[dict, dict]:
    title = {lang: getattr(body.title, lang).strip() for lang in LANGS}
    text = {lang: getattr(body.body, lang).strip() for lang in LANGS}
    if not any(title.values()):
        raise ApiError(400, "title_required", "Kamida bitta tilda sarlavha yozing.",
                       en="Write a title in at least one language.")
    for lang in LANGS:
        if len(title[lang]) > TITLE_MAX:
            raise ApiError(400, "title_too_long", f"Sarlavha {TITLE_MAX} belgidan oshmasin ({lang.upper()}).",
                           en=f"The title must not exceed {TITLE_MAX} characters ({lang.upper()}).")
        if text[lang] and not title[lang]:
            raise ApiError(400, "title_required", f"{lang.upper()} matni bor, lekin sarlavhasi yo'q.",
                           en=f"The {lang.upper()} text has no title.")
    return title, text


def _targets(db: Database, emails: list[str]) -> list[int]:
    wanted = sorted({e.strip().lower() for e in emails if e.strip()})
    if not wanted:
        raise ApiError(400, "no_recipients", "Kamida bitta foydalanuvchi emailini yozing.",
                       en="Enter at least one user's email.")
    rows = db.all("SELECT id, lower(email) AS email FROM users WHERE lower(email) = ANY(?)", (wanted,))
    found = {r["email"] for r in rows}
    missing = [e for e in wanted if e not in found]
    if missing:
        shown = ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else "")
        raise ApiError(400, "unknown_recipients", f"Bunday foydalanuvchi yo'q: {shown}",
                       en=f"No such user: {shown}")
    return [r["id"] for r in rows]


def admin_out(db: Database, row) -> dict:
    targets = []
    if row["audience"] == "users":
        targets = [r["email"] for r in db.all(
            "SELECT u.email FROM notification_targets t JOIN users u ON u.id = t.user_id"
            " WHERE t.notification_id = ? ORDER BY u.email LIMIT 20", (row["id"],))]
    return {**notification_out(row), "audience": row["audience"], "targets": targets,
            "target_count": row["target_count"], "read_count": row["read_count"]}


ADMIN_SELECT = """
SELECT n.*,
  (SELECT COUNT(*) FROM notification_targets t WHERE t.notification_id = n.id) AS target_count,
  (SELECT COUNT(*) FROM notification_reads r WHERE r.notification_id = n.id) AS read_count
FROM notifications n
"""


@admin_router.get("/notifications")
def admin_list(db: Database = Depends(get_db)):
    rows = db.all(ADMIN_SELECT + " ORDER BY n.created_at DESC, n.id DESC LIMIT 200")
    return {"items": [admin_out(db, r) for r in rows]}


@admin_router.post("/notifications")
def admin_create(body: NotificationIn, request: Request, admin=Depends(require_admin),
                 db: Database = Depends(get_db)):
    title, text = _clean(body)
    user_ids = _targets(db, body.emails) if body.audience == "users" else []
    with db.tx() as c:
        nid = c.execute(
            "INSERT INTO notifications(kind, audience, title_ru, title_uz, title_en, body_ru, body_uz, body_en,"
            " created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (body.kind, body.audience, title["ru"], title["uz"], title["en"], text["ru"], text["uz"], text["en"],
             admin["id"], now())).lastrowid
        for uid in user_ids:
            c.execute("INSERT INTO notification_targets(notification_id, user_id) VALUES (?,?)"
                      " ON CONFLICT DO NOTHING", (nid, uid))
    audit.record(db, admin=dict(admin), action="notification_create", target=f"notification:{nid}", ok=True,
                 detail=f"{body.kind} {body.audience} {len(user_ids)}", ip=client_ip(request))
    return admin_out(db, db.one(ADMIN_SELECT + " WHERE n.id = ?", (nid,)))


@admin_router.delete("/notifications/{nid}")
def admin_delete(nid: int, request: Request, admin=Depends(require_admin), db: Database = Depends(get_db)):
    with db.tx() as c:
        gone = c.execute("DELETE FROM notifications WHERE id = ?", (nid,)).rowcount
    if not gone:
        raise ApiError(404, "not_found", "Bildirishnoma topilmadi.", en="Notification not found.")
    audit.record(db, admin=dict(admin), action="notification_delete", target=f"notification:{nid}", ok=True,
                 ip=client_ip(request))
    return {"ok": True}
