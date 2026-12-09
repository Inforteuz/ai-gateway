"""/portal/auth/*: login, logout, registration, password change."""
from __future__ import annotations

import hmac
import logging
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field

from . import branding
from . import abuse, avatar, captcha, login_guard, mailer, oauth, password_reset, referral, security
from .common import (CURRENCIES, SESSION_COOKIE, TERMS_VERSION, ApiError, client_ip, create_user, csrf_guard, get_db,
                     optional_user, public_user, require_user)
from .db import Database, now

log = logging.getLogger("auth")

router = APIRouter(prefix="/portal/auth", dependencies=[Depends(csrf_guard)], tags=["auth"])

LOGIN_WINDOW = 15 * 60
MAX_FAILS_PER_IP = 20
MAX_FAILS_PER_EMAIL = 8

# reCAPTCHA v3 token (see captcha.py). Ignored when captcha is disabled.
CaptchaField = Field(default="", max_length=captcha.TOKEN_MAX)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    # "Remember me" checkbox. When unchecked the session is short, so it
    # does not linger on a shared or foreign computer. Without this field
    # pydantic would silently drop it and the checkbox would do nothing.
    remember: bool = True
    captcha_token: str = CaptchaField
    # Interface language, for the emailed sign-in code
    lang: Literal["uz", "ru", "en"] = "uz"


class CodeIn(BaseModel):
    code: str = Field(min_length=4, max_length=20)


class ResendIn(BaseModel):
    lang: Literal["uz", "ru", "en"] = "uz"


# Wrong second-step codes per account in LOGIN_WINDOW, across challenges: whoever knows the
# password can start new challenges, so the per-challenge limit alone is not enough.
MAX_BAD_CODES_PER_USER = 10


class RegisterIn(BaseModel):
    email: EmailStr
    name: str = Field(default="", max_length=80)
    password: str = Field(min_length=8, max_length=200)
    captcha_token: str = CaptchaField
    # Code from the referral link. If empty the `sf_ref` cookie is used (the frontend stores both).
    ref: str = Field(default="", max_length=32)
    # Display currency picked on the sign-up form; changeable later in the profile
    currency: Literal["uzs", "usd"] = "uzs"
    # The sign-up form's "I have read and accept the terms" box; no account is made without it
    accept_terms: bool = False


def _ref_code(request: Request, explicit: str = "") -> str | None:
    """Referral code: from the request body first, else from the cookie (survives OAuth redirects)."""
    return referral.normalize_code(explicit) or referral.normalize_code(request.cookies.get(referral.REF_COOKIE))


def _device(request: Request) -> str | None:
    return referral.normalize_device(request.cookies.get(referral.DEVICE_COOKIE))


# The display currency the visitor picked before signing in (the frontend writes this cookie
# whenever it changes). Google and Telegram sign-up cannot carry it in the body: the Google
# flow is a redirect, and every field of the Telegram widget result is covered by its signature.
CURRENCY_COOKIE = "sf_currency"


def _currency(request: Request) -> str:
    value = request.cookies.get(CURRENCY_COOKIE)
    return value if value in CURRENCIES else "uzs"


class PasswordIn(BaseModel):
    current: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=8, max_length=200)


# Session lifetime in hours when "remember me" is unchecked. The cookie
# survives closing the browser but not the end of the day, which protects
# against a session left behind on a shared computer.
SHORT_SESSION_HOURS = 12


def _start_session(request: Request, response: Response, db: Database, user_id: int,
                   remember: bool = True, password_hash: str | None = None) -> None:
    token = security.new_session_token()
    cfg = request.app.state.config
    lifetime = cfg.session_days * 86400 if remember else SHORT_SESSION_HOURS * 3600
    ts = now()
    with db.tx() as c:
        if password_hash is not None and not db.one(
            "SELECT 1 FROM users WHERE id=? AND status='active' AND password_hash=?", (user_id, password_hash)
        ):
            raise ApiError(401, "invalid_credentials", "Email yoki parol noto'g'ri.", "authentication_error")
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (ts,))
        c.execute(
            "INSERT INTO sessions(id, user_id, created_at, expires_at, ip, user_agent) VALUES (?,?,?,?,?,?)",
            (security.sha256_hex(token), user_id, ts, ts + lifetime, client_ip(request),
             (request.headers.get("user-agent") or "")[:200]),
        )
        c.execute("UPDATE users SET last_login_at=? WHERE id=?", (ts, user_id))
    response.set_cookie(
        SESSION_COOKIE, token, max_age=lifetime, httponly=True,
        secure=cfg.cookie_secure, samesite="lax", path="/",
    )


def _ua(request: Request) -> str:
    return (request.headers.get("user-agent") or "")[:300]


def _history(request: Request, db: Database, *, method: str, result: str, user_id: int | None = None,
             email: str = "") -> None:
    login_guard.record(db, method=method, result=result, ip=client_ip(request), user_agent=_ua(request),
                       user_id=user_id, email=email)


def _step_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(login_guard.CHALLENGE_COOKIE, token, max_age=login_guard.CHALLENGE_TTL, httponly=True,
                        secure=request.app.state.config.cookie_secure, samesite="lax", path="/portal/auth")


def _send_email_code(db: Database, token: str, email: str, lang: str) -> None:
    code = login_guard.issue_email_code(db, token)
    subject, text = login_guard.email_message(code, lang)
    try:
        mailer.send(db, email, subject, text)
    except mailer.MailError:
        raise ApiError(503, "code_not_sent", "Kodni emailga yuborib bo'lmadi. Birozdan keyin qayta urinib ko'ring.",
                       "api_error") from None


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Database = Depends(get_db)):
    limiter = request.app.state.auth_limiter
    ip, email = client_ip(request), body.email.lower()
    limits = {("ip", ip): MAX_FAILS_PER_IP, ("email", email): MAX_FAILS_PER_EMAIL}
    allowed, retry_after = limiter.reserve(limits)
    if not allowed:
        raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry_after)})
    failed = False
    try:
        _login_captcha(request, db, body.captcha_token, ip, email)
        row = db.one("SELECT * FROM users WHERE email=?", (email,))
        password_hash = row["password_hash"] if row else None
        has_password = security.has_password(password_hash)
        ok = security.verify_password(body.password, password_hash if has_password else security.DUMMY_HASH)
        failed = not has_password or not ok
    finally:
        limiter.finish(limits, failed=failed)
    if failed:
        _history(request, db, method="password", result="bad_password" if row else "no_account",
                 user_id=row["id"] if row else None, email=email)
        raise ApiError(401, "invalid_credentials", "Email yoki parol noto'g'ri.", "authentication_error")
    if row["status"] != "active":
        _history(request, db, method="password", result="blocked", user_id=row["id"], email=email)
    if row["status"] == "blocked":
        raise ApiError(403, "account_blocked", "Hisobingiz bloklangan. Administrator bilan bog'laning.",
                       "permission_error")
    if row["status"] != "active":
        raise ApiError(403, "account_suspended", "Hisobingiz to'xtatilgan. Administrator bilan bog'laning.",
                       "permission_error")
    limiter.reset(("email", email))
    # Second step: the authenticator code when it is on, else an emailed code after a long absence.
    kind = "totp" if login_guard.totp_on(row) else ("email" if login_guard.needs_email_code(db, row) else None)
    if kind:
        token = login_guard.create_challenge(db, user_id=row["id"], kind=kind, method="password",
                                             remember=body.remember, password_hash=row["password_hash"])
        if kind == "email":
            try:
                _send_email_code(db, token, row["email"], body.lang)
            except ApiError:
                login_guard.drop_challenge(db, token)
                _history(request, db, method="password", result="mail_failed", user_id=row["id"], email=email)
                raise
        _history(request, db, method="password", result="code_sent" if kind == "email" else "totp_asked",
                 user_id=row["id"], email=email)
        _step_cookie(request, response, token)
        return {"user": None, "step": _step_info(db, login_guard.get_challenge(db, token))}
    _start_session(request, response, db, row["id"], remember=body.remember, password_hash=row["password_hash"])
    _history(request, db, method="password", result="ok", user_id=row["id"], email=email)
    return {"user": public_user(row)}


def _step_info(db: Database, ch) -> dict:
    user = login_guard.pending_user(db, ch)
    return {"kind": ch["kind"],
            "email": login_guard.mask_email(user["email"]) if user and ch["kind"] == "email" else "",
            "resend_in": login_guard.wait_seconds(ch) if ch["kind"] == "email" else 0}


@router.get("/login/step")
def login_step(request: Request, db: Database = Depends(get_db)):
    """The second step waiting in this browser, if any (the login page asks after a Google or
    Telegram redirect, and after a reload)."""
    ch = login_guard.get_challenge(db, request.cookies.get(login_guard.CHALLENGE_COOKIE))
    return {"step": _step_info(db, ch) if ch else None}


@router.post("/login/verify")
def login_verify(body: CodeIn, request: Request, response: Response, db: Database = Depends(get_db)):
    token = request.cookies.get(login_guard.CHALLENGE_COOKIE) or ""
    ch = login_guard.get_challenge(db, token)
    if ch is None:
        raise ApiError(400, "login_step_expired", "Kirish vaqti tugadi. Qaytadan kiring.")
    limiter = request.app.state.auth_limiter
    limits = {("code", str(ch["user_id"])): MAX_BAD_CODES_PER_USER, ("ip", client_ip(request)): MAX_FAILS_PER_IP}
    allowed, retry_after = limiter.reserve(limits)
    if not allowed:
        raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry_after)})
    failed = True
    try:
        try:
            ch = login_guard.check_challenge(db, token, body.code)
        except ApiError as exc:
            user = login_guard.pending_user(db, ch)
            _history(request, db, method=ch["method"],
                     result="code_expired" if exc.code == "login_step_expired" else "bad_code",
                     user_id=ch["user_id"], email=user["email"] if user else "")
            raise
        failed = False
    finally:
        limiter.finish(limits, failed=failed)
    user = db.one("SELECT * FROM users WHERE id=?", (ch["user_id"],))
    if not user or user["status"] != "active":
        raise ApiError(403, "account_suspended", "Hisobingiz to'xtatilgan. Administrator bilan bog'laning.",
                       "permission_error")
    _start_session(request, response, db, user["id"], remember=bool(ch["remember"]),
                   password_hash=ch["password_hash"])
    response.delete_cookie(login_guard.CHALLENGE_COOKIE, path="/portal/auth")
    _history(request, db, method=ch["method"], result="ok", user_id=user["id"], email=user["email"])
    return {"user": public_user(user)}


@router.post("/login/resend")
def login_resend(body: ResendIn, request: Request, db: Database = Depends(get_db)):
    token = request.cookies.get(login_guard.CHALLENGE_COOKIE) or ""
    ch = login_guard.get_challenge(db, token)
    if ch is None or ch["kind"] != "email":
        raise ApiError(400, "login_step_expired", "Kirish vaqti tugadi. Qaytadan kiring.")
    user = login_guard.pending_user(db, ch)
    if not user or user["status"] != "active":
        raise ApiError(400, "login_step_expired", "Kirish vaqti tugadi. Qaytadan kiring.")
    _send_email_code(db, token, user["email"], body.lang)
    return {"step": _step_info(db, login_guard.get_challenge(db, token))}


@router.post("/login/cancel")
def login_cancel(request: Request, response: Response, db: Database = Depends(get_db)):
    token = request.cookies.get(login_guard.CHALLENGE_COOKIE)
    if token:
        login_guard.drop_challenge(db, token)
    response.delete_cookie(login_guard.CHALLENGE_COOKIE, path="/portal/auth")
    return {"ok": True}


def _login_captcha(request: Request, db: Database, token: str, ip: str, email: str) -> None:
    """Login captcha: always, or after N failed attempts, depending on settings.

    Failed attempts are counted by the same rate limiter as above (15-minute
    window, separately per IP and per email). A regular user never sees the
    captcha, while a password-guessing bot stops after attempt N: without a
    captcha the password is not checked at all.
    """
    cfg = captcha.settings(db, request.app.state.config)
    if cfg is None:
        return
    n = cfg["login_after_fails"]
    if n:
        limiter = request.app.state.auth_limiter
        if limiter.count(("ip", ip)) < n and limiter.count(("email", email)) < n:
            return
    captcha.verify(request, db, token, "login")


@router.post("/logout")
def logout(request: Request, response: Response, db: Database = Depends(get_db)):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with db.tx() as c:
            c.execute("DELETE FROM sessions WHERE id=?", (security.sha256_hex(token),))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


def _site(settings: dict) -> dict:
    """Site info plus `usd_rate`: UZS per 1 USD at the last accepted Central Bank rate (app/fx.py),
    or None before the first fetch. The console uses it only to SHOW amounts in dollars;
    billing stays in so'm."""
    try:
        micro = int(settings.get("fx_usd_uzs") or 0)
    except ValueError:
        micro = 0
    return {**branding.site_info(), "usd_rate": round(micro / 1_000_000, 2) if micro > 0 else None}


@router.get("/me")
def me(user=Depends(optional_user), db: Database = Depends(get_db)):
    settings = db.get_settings()
    free_mode = settings.get("free_mode") == "1"
    if user is None:
        return {"user": None, "registration_open": settings.get("registration_open") == "1", "free_mode": free_mode,
                "site": _site(settings)}
    # `avatar`: when the profile photo last changed (the image URL's cache key), None without one
    out = {**public_user(user), "avatar": avatar.avatar_version(db, user["id"])}
    return {"user": out, "registration_open": False, "free_mode": free_mode, "site": _site(settings)}


@router.post("/register")
def register(body: RegisterIn, request: Request, response: Response, db: Database = Depends(get_db)):
    settings = db.get_settings()
    if settings.get("registration_open") != "1":
        raise ApiError(403, "registration_closed", "Ro'yxatdan o'tish hozircha yopiq. Administratordan taklif so'rang.",
                       "permission_error")
    ip = client_ip(request)
    allowed, _ = request.app.state.signup_limiter.allow(ip, 5)
    if not allowed:
        raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.", "rate_limit_error")
    if not body.accept_terms:
        raise ApiError(400, "terms_required", "Ro'yxatdan o'tish uchun foydalanish shartlarini qabul qiling.")
    captcha.verify(request, db, body.captcha_token, "register")
    password_hash = security.hash_password(body.password)
    with db.tx() as c:
        settings = db.get_settings()
        if settings.get("registration_open") != "1":
            raise ApiError(403, "registration_closed", "Ro'yxatdan o'tish hozircha yopiq. Administratordan taklif so'rang.",
                           "permission_error")
        abuse.check_signup(db, ip)
        bonus, bonus_limited = abuse.signup_bonus(db, ip, int(settings.get("signup_bonus_micro", "0")))
        uid = create_user(db, email=body.email, name=body.name, password=None, password_hash=password_hash,
                          bonus_micro=bonus, signup_ip=ip, referral_code=_ref_code(request, body.ref),
                          signup_method="password", device=_device(request), currency=body.currency)
        c.execute("UPDATE users SET terms_version=?, terms_accepted_at=? WHERE id=?", (TERMS_VERSION, now(), uid))
        _start_session(request, response, db, uid)
    response.delete_cookie(referral.REF_COOKIE, path="/")  # the code has been used
    row = db.one("SELECT * FROM users WHERE id=?", (uid,))
    return {"user": public_user(row), "bonus_micro": bonus,
            "bonus_limited": bonus_limited}


@router.post("/accept-terms")
def accept_terms(user=Depends(require_user), db: Database = Depends(get_db)):
    """The signed-in user read the terms in force and accepted them (Google and Telegram sign-ups,
    and everyone who signed up before the terms changed, pass through here)."""
    with db.tx() as c:
        c.execute("UPDATE users SET terms_version=?, terms_accepted_at=? WHERE id=?", (TERMS_VERSION, now(), user["id"]))
    return {"user": public_user(db.one("SELECT * FROM users WHERE id=?", (user["id"],)))}


@router.post("/password")
def change_password(body: PasswordIn, request: Request, user=Depends(require_user), db: Database = Depends(get_db)):
    row = db.one("SELECT password_hash FROM users WHERE id=?", (user["id"],))
    if not security.has_password(row["password_hash"]):
        # Accounts created via Google/Telegram have no password to change.
        raise ApiError(400, "no_password",
                       "Bu hisobga Google yoki Telegram orqali kirilgan — parol o'rnatilmagan. "
                       "Parol kerak bo'lsa, administrator bilan bog'laning.")
    # A stolen session must not be able to guess the current password (security audit 2026-12-09):
    # 10 tries per account in 15 minutes.
    ok, retry = request.app.state.auth_limiter.allow(("password-change", user["id"]), MAX_PASSWORD_CHANGE_TRIES)
    if not ok:
        raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry)})
    if not security.verify_password(body.current, row["password_hash"]):
        raise ApiError(400, "password_mismatch", "Joriy parol noto'g'ri.")
    keep = security.sha256_hex(request.cookies.get(SESSION_COOKIE, ""))
    new_hash = security.hash_password(body.new)
    with db.tx() as c:
        if not optional_user(request, db):
            raise ApiError(401, "not_authenticated", "Tizimga kiring.", "authentication_error")
        updated = c.execute("UPDATE users SET password_hash=? WHERE id=? AND password_hash=?",
                            (new_hash, user["id"], row["password_hash"]))
        if not updated.rowcount:
            raise ApiError(400, "password_mismatch", "Joriy parol noto'g'ri.")
        password_reset.invalidate_pending(c, user["id"])
        c.execute("DELETE FROM sessions WHERE user_id=? AND id<>?", (user["id"], keep))  # sign out other devices
    return {"ok": True}


# --- Password reset via the Telegram bot ------------------------------------
#
# The response is always the same: whether the email exists or has Telegram
# linked must not be observable from outside, otherwise this becomes an
# account enumeration tool. Details go to the log only.

class ForgotIn(BaseModel):
    email: EmailStr
    captcha_token: str = CaptchaField


class ResetTokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class ResetIn(ResetTokenIn):
    password: str = Field(min_length=8, max_length=200)


MAX_PASSWORD_CHANGE_TRIES = 10
# Reset messages to one address, per hour: bounds how often a stranger can make someone's
# Telegram buzz with reset links (security audit 2026-12-09).
MAX_RESETS_PER_EMAIL = 3

FORGOT_RESPONSE = {"ok": True, "detail": "Agar bu email bizda ro'yxatdan o'tgan va unga "
                               "Telegram ulangan bo'lsa, tiklash havolasi "
                               "Telegramga yuborildi."}


@router.post("/password/forgot")
async def password_forgot(body: ForgotIn, request: Request, background: BackgroundTasks,
                          db: Database = Depends(get_db)):
    ip = client_ip(request)
    # Rate limit: prevents flooding Telegram with messages through
    # repeated requests from one IP.
    ok, retry = request.app.state.ip_rpm.allow(("forgot", ip), 5)
    if not ok:
        raise ApiError(429, "too_many_requests",
                       f"Juda ko'p urinish. {retry} soniyadan keyin qayta urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry)})
    # Captcha BEFORE the email lookup: its error does not reveal whether the account
    # exists, and a bot cannot flood other people's Telegram.
    await run_in_threadpool(captcha.verify, request, db, body.captcha_token, "password_reset")

    # Counted on the address as typed, whether or not it has an account, and answered the same
    # way: the limit itself reveals nothing.
    sent, _ = request.app.state.signup_limiter.allow(("reset-email", body.email.lower()), MAX_RESETS_PER_EMAIL)
    if not sent:
        return FORGOT_RESPONSE
    result = await run_in_threadpool(password_reset.create_request, db, body.email, ip)
    if result is None:
        return FORGOT_RESPONSE

    chat_id, token = result
    s = await run_in_threadpool(db.get_settings)
    # the login bot only: the alert bot is the owner's ops bot and never writes to users
    bot_token = (s.get("telegram_login_token") or "").strip()
    if not bot_token:
        log.warning("password reset: Telegram bot is not configured")
        return FORGOT_RESPONSE

    # Never built from the Host header: a forged Host would send the victim a link to another site
    base = oauth.site_url(s)
    if not base:
        log.warning("password reset: site_base_url / SF_SITE_URL is not set, link not sent")
        return FORGOT_RESPONSE
    link = f"{base}/reset-password#token={token}"
    # Sent after the answer: awaiting Telegram here made the reply slower exactly when the
    # address had an account with Telegram, which told a stranger so (security audit 2026-12-09).
    background.add_task(_send_reset_message, request.app.state.notify_http, bot_token, chat_id, link)
    return FORGOT_RESPONSE


async def _send_reset_message(http, bot_token: str, chat_id, link: str) -> None:
    try:
        r = await http.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": password_reset.message_text(link),
                  "disable_web_page_preview": True})
        if r.status_code != 200:
            log.warning("password reset message not sent: HTTP %s", r.status_code)
    except Exception as e:
        log.warning("password reset message not sent: %s", type(e).__name__)


@router.post("/password/reset-check")
async def password_reset_check(body: ResetTokenIn, db: Database = Depends(get_db)):
    """Whether the link is still valid when the page opens, so the user does not
    see 'link expired' only after typing the new password."""
    uid = await run_in_threadpool(password_reset.check_token, db, body.token)
    return {"valid": uid is not None}


@router.post("/password/reset")
async def password_reset_apply(body: ResetIn, db: Database = Depends(get_db)):
    ok = await run_in_threadpool(password_reset.reset_password, db, body.token, body.password)
    if not ok:
        raise ApiError(400, "invalid_token",
                       "Havola eskirgan yoki allaqachon ishlatilgan. "
                       "Yangi havola so'rang.")
    return {"ok": True}


# --- Sign-in via Google and Telegram ----------------------------------------
#
# Both flows return an internal redirect with a public error code on failure.

def _oauth_done(request: Request, db: Database, user_id: int, method: str) -> RedirectResponse:
    row = db.one("SELECT id, email, totp_secret, totp_enabled_at FROM users WHERE id=?", (user_id,))
    if row and login_guard.totp_on(row):
        # Two-step sign-in is on: the login page asks for the authenticator code first.
        token = login_guard.create_challenge(db, user_id=user_id, kind="totp", method=method, remember=True,
                                             password_hash=None)
        response = RedirectResponse("/login?step=1", status_code=303)
        _step_cookie(request, response, token)
        _history(request, db, method=method, result="totp_asked", user_id=user_id, email=row["email"])
    else:
        response = RedirectResponse("/app", status_code=303)
        _start_session(request, response, db, user_id)
        _history(request, db, method=method, result="ok", user_id=user_id, email=row["email"] if row else "")
    response.delete_cookie(oauth.OAUTH_COOKIE, path="/")
    response.delete_cookie(referral.REF_COOKIE, path="/")
    return response


def _oauth_fail(code: str) -> RedirectResponse:
    response = RedirectResponse(f"/login?oauth_error={code}", status_code=303)
    response.delete_cookie(oauth.OAUTH_COOKIE, path="/")
    return response


@router.get("/providers")
async def providers(request: Request, db: Database = Depends(get_db)):
    """Tells the login page which buttons to show.

    Returns empty values when keys are not configured, so the button is not drawn at all.
    """
    return {"google": oauth.google_ready(db),
            "telegram": await oauth.telegram_bot_username(request.app.state),
            # reCAPTCHA v3: {"site_key", "login_after_fails"} or None (disabled)
            "captcha": await run_in_threadpool(captcha.settings, db, request.app.state.config)}


@router.get("/google/start")
def google_start(request: Request, db: Database = Depends(get_db)):
    url, state = oauth.google_start(db, request)
    response = RedirectResponse(url, status_code=303)
    # State, PKCE verifier and nonce: only in this browser, only for 10 minutes.
    response.set_cookie(oauth.OAUTH_COOKIE, state, max_age=oauth.OAUTH_TTL, httponly=True,
                        secure=request.app.state.config.cookie_secure, samesite="lax", path="/")
    return response


@router.get("/google/callback")
async def google_callback(request: Request, db: Database = Depends(get_db)):
    q = request.query_params
    if q.get("error"):
        return _oauth_fail("google_cancelled")
    code, state = q.get("code", ""), q.get("state", "")
    stored = (request.cookies.get(oauth.OAUTH_COOKIE) or "").split("|")
    if len(stored) != 3 or not code or not state or not hmac.compare_digest(stored[0], state):
        # State mismatch: the request did not come from a flow we started (CSRF).
        return _oauth_fail("google_state")
    _, verifier, nonce = stored
    try:
        r = await request.app.state.notify_http.post(
            oauth.GOOGLE_TOKEN_URL, data=oauth.google_exchange_form(db, request, code, verifier))
        data = r.json() if r.content else {}
    except Exception:
        return _oauth_fail("google_unreachable")
    if r.status_code != 200 or not data.get("id_token"):
        return _oauth_fail("google_rejected")
    client_id, _ = oauth.google_keys(db)
    try:
        claims = oauth.id_token_claims(data["id_token"], client_id=client_id, nonce=nonce)
        uid, _bonus, _new = oauth.link_or_create(
            db, provider="google", external_id=str(claims["sub"]),
            email=claims["email"], name=(claims.get("name") or "")[:80], ip=client_ip(request),
            referral_code=_ref_code(request), device=_device(request), currency=_currency(request))
    except ApiError as exc:
        return _oauth_fail(exc.code)
    return _oauth_done(request, db, uid, "google")


@router.post("/telegram/callback")
def telegram_callback(body: dict[str, str | int], request: Request, db: Database = Depends(get_db)):
    """Accept a signed widget result over the portal's CSRF-protected POST."""
    data = {key: str(value) for key, value in body.items()}
    try:
        fields = oauth.verify_telegram(data, oauth.telegram_token(db, fresh=True))
        expires_at = int(fields["auth_date"]) + oauth.TELEGRAM_MAX_AGE + 1
        digest = data["hash"].strip().lower()
        with db.tx() as c:
            c.execute("DELETE FROM telegram_assertions WHERE expires_at <= ?", (now(),))
            inserted = c.execute(
                "INSERT INTO telegram_assertions(digest, expires_at) VALUES (?,?) ON CONFLICT DO NOTHING",
                (digest, expires_at),
            )
            if not inserted.rowcount:
                return _oauth_fail("telegram_expired")
            uid, _bonus, _new = oauth.link_or_create(
                db, provider="telegram", external_id=str(fields["id"]), email="",
                name=oauth.telegram_name(fields)[:80], ip=client_ip(request),
                referral_code=_ref_code(request), device=_device(request), currency=_currency(request))
            return _oauth_done(request, db, uid, "telegram")
    except ApiError as exc:
        return _oauth_fail(exc.code)
