"""Automatic archiving of accounts that never did anything (owner's call 2026-12-05).

An account that signed up and then, for `inactive_account_days` days (default 5, "0" = off), sent
no request at all is most likely a bot or an abandoned sign-up. Such accounts are archived the way
an administrator archives one (routes_admin.archive_user): status 'archived', every key revoked,
every session and pending password-reset link dropped. Nothing is deleted: the row, its email and
its ledger stay, so the same email cannot sign up again for a second bonus, and an administrator
can bring the account back (POST /portal/admin/users/{id}/restore).

"Did anything" is any trace a person leaves: a request in usage_logs (refused ones included), a
ledger entry other than the signup bonus (top-up, referral reward, adjustment), a top-up request,
a support message, a Playground picture or video, or a sign-in in the last N days. Staff accounts
are never touched.
"""
from __future__ import annotations

import asyncio
import logging

from fastapi.concurrency import run_in_threadpool

from . import audit, password_reset
from .db import Database, now

log = logging.getLogger("inactive_accounts")

SETTING = "inactive_account_days"
FIRST_RUN_DELAY = 600      # s after start: a restart loop must not archive anything in a hurry
CHECK_EVERY = 3600         # s
SYSTEM = {"id": None, "email": "system:inactive"}

# A trace of a person in any of these tables keeps the account.
_ACTIVITY = (
    "SELECT 1 FROM usage_logs WHERE user_id=u.id",
    "SELECT 1 FROM ledger WHERE user_id=u.id AND kind <> 'bonus'",
    "SELECT 1 FROM topup_requests WHERE user_id=u.id",
    "SELECT 1 FROM support_messages WHERE user_id=u.id",
    "SELECT 1 FROM support_threads WHERE user_id=u.id",
    "SELECT 1 FROM playground_image_jobs WHERE user_id=u.id",
    "SELECT 1 FROM playground_media WHERE user_id=u.id",
    "SELECT 1 FROM video_jobs WHERE user_id=u.id",
)


def days_setting(db: Database) -> int:
    try:
        return max(0, int((db.get_settings().get(SETTING) or "0").strip()))
    except ValueError:
        return 0


def _where(cutoff: int) -> tuple[str, list]:
    sql = ("u.role='user' AND u.status='active' AND u.created_at < ?"
           " AND (u.last_login_at IS NULL OR u.last_login_at < ?)"
           " AND NOT EXISTS (SELECT 1 FROM sessions s WHERE s.user_id=u.id AND s.created_at >= ?)"
           + "".join(f" AND NOT EXISTS ({q})" for q in _ACTIVITY))
    return sql, [cutoff, cutoff, cutoff]


def candidates(db: Database, days: int, t: int | None = None) -> list[dict]:
    if days <= 0:
        return []
    where, args = _where((t or now()) - days * 86400)
    return [dict(r) for r in db.all(f"SELECT u.id, u.email, u.created_at FROM users u WHERE {where} ORDER BY u.id", args)]


def archive_inactive(db: Database, t: int | None = None) -> list[int]:
    """Archives every account that qualifies now. Returns their ids."""
    t = t or now()
    days = days_setting(db)
    done = []
    for row in candidates(db, days, t):
        where, args = _where(t - days * 86400)
        with db.tx() as c:
            # Checked again inside the write lock: a request may have arrived since the scan.
            if not c.execute(f"SELECT 1 FROM users u WHERE u.id=? AND {where}", [row["id"], *args]).fetchone():
                continue
            c.execute("UPDATE users SET status='archived' WHERE id=?", (row["id"],))
            c.execute("UPDATE api_keys SET status='revoked', revoked_at=? WHERE user_id=? AND status='active'",
                      (t, row["id"]))
            c.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            password_reset.invalidate_pending(c, row["id"])
        audit.record(db, admin=SYSTEM, action="user_archive_inactive", target=f"user:{row['id']}", ok=True,
                     detail=f"{row['email']}: no activity for {days} days after sign-up")
        done.append(row["id"])
    if done:
        log.warning("archived %d inactive account(s): %s", len(done), done)
    return done


async def loop(app) -> None:
    await asyncio.sleep(FIRST_RUN_DELAY)
    while True:
        try:
            await run_in_threadpool(archive_inactive, app.state.db)
        except Exception as e:
            log.warning("inactive account check failed: %s", type(e).__name__)
        await asyncio.sleep(CHECK_EVERY)
