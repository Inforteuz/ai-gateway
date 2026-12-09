"""Two-step sign-in in the profile, and the sign-in history and mail test for the admin.

The sign-in side of all this (second step, emailed codes, history rows) is in login_guard.py
and routes_auth.py.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, EmailStr, Field

from . import audit, branding, login_guard, mailer, security, totp
from .common import ApiError, client_ip, csrf_guard, get_db, require_admin, require_user
from .db import Database, now

router = APIRouter(prefix="/portal/account/security", dependencies=[Depends(csrf_guard)], tags=["account"])
admin_router = APIRouter(prefix="/portal/admin", dependencies=[Depends(csrf_guard), Depends(require_admin)],
                         tags=["admin"])

# A setup secret that is never confirmed stops working after this long.
SETUP_TTL = 15 * 60


class CodeIn(BaseModel):
    code: str = Field(min_length=4, max_length=20)


class SetupIn(BaseModel):
    password: str = Field(default="", max_length=200)


# Password tries when turning two-step sign-in on, per account in the auth limiter's window.
MAX_SETUP_PASSWORD_TRIES = 10


def _row(db: Database, user_id: int):
    return db.one("SELECT id, email, password_hash, totp_secret, totp_pending, totp_enabled_at, totp_recovery"
                  " FROM users WHERE id=?", (user_id,))


def _state(db: Database, row) -> dict:
    return {"totp": login_guard.totp_on(row),
            "enabled_at": row["totp_enabled_at"] if login_guard.totp_on(row) else None,
            "recovery_left": login_guard.recovery_left(row) if login_guard.totp_on(row) else 0,
            "has_password": security.has_password(row["password_hash"]),
            # the emailed code after a long absence (shown as a note in the profile)
            "email_days": login_guard.email_days(db),
            "email_check": login_guard.can_email(row["email"]) and login_guard.email_days(db) > 0
            and mailer.configured(db)}


@router.get("")
def state(user=Depends(require_user), db: Database = Depends(get_db)):
    return _state(db, _row(db, user["id"]))


@router.post("/2fa/setup")
def setup(request: Request, body: SetupIn | None = None, user=Depends(require_user), db: Database = Depends(get_db)):
    row = _row(db, user["id"])
    if login_guard.totp_on(row):
        raise ApiError(400, "totp_already_on", "Ikki bosqichli kirish allaqachon yoqilgan.")
    # A stolen session alone must not turn two-step sign-in on with the thief's phone and lock the owner
    # out (security audit 2026-12-09): an account with a password confirms it first. Accounts that only
    # sign in with Google or Telegram have no password to ask for.
    if security.has_password(row["password_hash"]):
        ok, retry = request.app.state.auth_limiter.allow(("totp-setup-pw", user["id"]), MAX_SETUP_PASSWORD_TRIES)
        if not ok:
            raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                           "rate_limit_error", {"Retry-After": str(retry)})
        password = body.password if body else ""
        if not password:
            raise ApiError(400, "password_required", "Joriy parolni kiriting.")
        if not security.verify_password(password, row["password_hash"]):
            raise ApiError(400, "password_mismatch", "Joriy parol noto'g'ri.")
    secret = totp.new_secret()
    with db.tx() as c:
        c.execute("UPDATE users SET totp_pending=? WHERE id=?", (f"{now()}|{login_guard.seal(secret)}", user["id"]))
    uri = totp.otpauth_uri(secret, row["email"] if login_guard.can_email(row["email"]) else f"id{row['id']}",
                           branding.BRAND_NAME)
    return {"secret": secret, "uri": uri, "qr_svg": totp.qr_svg(uri)}


def _pending_secret(row) -> str | None:
    stamp, _, sealed = (row["totp_pending"] or "").partition("|")
    try:
        if not sealed or now() - int(stamp) > SETUP_TTL:
            return None
    except ValueError:
        return None
    return login_guard.unseal(sealed)


@router.post("/2fa/enable")
def enable(body: CodeIn, request: Request, user=Depends(require_user), db: Database = Depends(get_db)):
    ok, retry = request.app.state.ip_rpm.allow(("totp-setup", user["id"]), 10)
    if not ok:
        raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry)})
    row = _row(db, user["id"])
    if login_guard.totp_on(row):
        raise ApiError(400, "totp_already_on", "Ikki bosqichli kirish allaqachon yoqilgan.")
    secret = _pending_secret(row)
    if not secret:
        raise ApiError(400, "totp_setup_expired", "Sozlash vaqti tugadi. Qaytadan boshlang.")
    step = totp.matching_step(secret, body.code)
    if step is None:
        raise ApiError(400, "bad_code", "Kod noto'g'ri.")
    codes, hashes = login_guard.new_recovery_codes()
    with db.tx() as c:
        c.execute("UPDATE users SET totp_secret=?, totp_pending=NULL, totp_enabled_at=?, totp_last_step=?,"
                  " totp_recovery=? WHERE id=?", (login_guard.seal(secret), now(), step, hashes, user["id"]))
    login_guard.record(db, method="settings", result="totp_on", ip=client_ip(request),
                       user_agent=request.headers.get("user-agent") or "", user_id=user["id"], email=row["email"])
    return {**_state(db, _row(db, user["id"])), "recovery_codes": codes}


@router.post("/2fa/disable")
def disable(body: CodeIn, request: Request, user=Depends(require_user), db: Database = Depends(get_db)):
    ok, retry = request.app.state.ip_rpm.allow(("totp-off", user["id"]), 10)
    if not ok:
        raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry)})
    if not login_guard.check_second_factor(db, user["id"], body.code):
        raise ApiError(400, "bad_code", "Kod noto'g'ri.")
    _clear(db, user["id"])
    login_guard.record(db, method="settings", result="totp_off", ip=client_ip(request),
                       user_agent=request.headers.get("user-agent") or "", user_id=user["id"], email=user["email"])
    return _state(db, _row(db, user["id"]))


@router.post("/2fa/recovery")
def new_recovery(body: CodeIn, request: Request, user=Depends(require_user), db: Database = Depends(get_db)):
    """New recovery codes; the old ones stop working."""
    ok, retry = request.app.state.ip_rpm.allow(("totp-rc", user["id"]), 10)
    if not ok:
        raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry)})
    if not login_guard.check_second_factor(db, user["id"], body.code):
        raise ApiError(400, "bad_code", "Kod noto'g'ri.")
    codes, hashes = login_guard.new_recovery_codes()
    with db.tx() as c:
        c.execute("UPDATE users SET totp_recovery=? WHERE id=?", (hashes, user["id"]))
    return {**_state(db, _row(db, user["id"])), "recovery_codes": codes}


def _clear(db: Database, user_id: int) -> None:
    with db.tx() as c:
        c.execute("UPDATE users SET totp_secret=NULL, totp_pending=NULL, totp_enabled_at=NULL, totp_last_step=0,"
                  " totp_recovery='[]' WHERE id=?", (user_id,))
        c.execute("DELETE FROM login_challenges WHERE user_id=? AND kind='totp'", (user_id,))


# --- admin -----------------------------------------------------------------------------------------------------

@admin_router.get("/logins")
def logins(q: str = Query(default="", max_length=120), failed: int = 0, user_id: int | None = None,
           before: int | None = None, limit: int = Query(default=100, ge=1, le=500),
           db: Database = Depends(get_db)):
    items = login_guard.history(db, user_id=user_id, q=q, failed_only=bool(failed), before_id=before, limit=limit)
    return {"items": items, "next": items[-1]["id"] if len(items) == limit else None}


@admin_router.post("/users/{user_id}/2fa/disable")
def admin_disable(user_id: int, request: Request, admin=Depends(require_admin), db: Database = Depends(get_db)):
    """For someone who lost the phone and the recovery codes."""
    row = db.one("SELECT id, email FROM users WHERE id=?", (user_id,))
    if row is None:
        raise ApiError(404, "user_not_found", "Foydalanuvchi topilmadi.")
    _clear(db, user_id)
    audit.record(db, admin=admin, action="user_2fa_off", target=f"user:{user_id}", ok=True, detail=row["email"],
                 ip=client_ip(request))
    return {"ok": True}


class MailTestIn(BaseModel):
    to: EmailStr | None = None   # empty = the admin's own email


@admin_router.post("/settings/mail-test")
async def mail_test(body: MailTestIn | None = None, admin=Depends(require_admin), db: Database = Depends(get_db)):
    """Sends a test message (to the given address, else the admin's own), so a wrong App
    Password shows up here and not when a user is waiting for a code."""
    to = str(body.to) if body and body.to else admin["email"]
    if not login_guard.can_email(to):
        raise ApiError(400, "mail_no_address", "Sizning hisobingizda email yo'q.")
    try:
        await run_in_threadpool(mailer.send, db, to, f"{branding.BRAND_NAME}: test",
                                "Email yuborish ishlayapti. / Отправка почты работает. / Mail sending works.")
    except mailer.MailError as e:
        raise ApiError(502, "mail_failed", f"Email yuborilmadi: {e}") from None
    return {"ok": True, "to": to}
