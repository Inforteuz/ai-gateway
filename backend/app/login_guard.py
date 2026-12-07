"""Sign-in history, two-step sign-in and emailed sign-in codes (owner's call 2026-12-07).

HISTORY: every sign-in and every failed attempt is written to `login_events` with the IP,
the place geoip gives for it, the browser's user agent, the method and the outcome. The
admin panel lists them. A write that fails never blocks a sign-in.

SECOND STEP: after the first step succeeds (password, Google or Telegram) the session is
not started yet when
  * the account has two-step sign-in on: the authenticator code is asked (any method);
  * a password sign-in comes after `login_email_after_days` days without a sign-in: a
    six-digit code goes to the account's email. This needs the mail sender (mailer.py);
    while it is not set up the check is skipped, so nobody is locked out by a missing setting.
The browser then holds a short-lived challenge cookie; only its sha256 is stored. Each
challenge allows a few wrong codes, then it is gone and the sign-in starts over.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets

from . import branding, geoip, mailer, security, totp
from .common import ApiError
from .db import Database, now

log = logging.getLogger("login_guard")

CHALLENGE_COOKIE = "sf_login_step"
CHALLENGE_TTL = 10 * 60
MAX_CODE_ATTEMPTS = 5
EMAIL_CODE_TTL = 10 * 60
RESEND_AFTER = 60
MAX_EMAIL_SENDS = 5
RECOVERY_CODES = 8
HISTORY_KEEP_DAYS = 365
EMAIL_DAYS_SETTING = "login_email_after_days"

METHODS = ("password", "google", "telegram", "settings")  # settings: 2FA turned on/off
# Outcomes kept in login_events.result.
RESULTS = (
    "ok",              # signed in
    "bad_password",    # wrong password (or the account has no password)
    "no_account",      # no account with this email
    "blocked",         # blocked, suspended or archived account
    "code_sent",       # first step passed, emailed code sent
    "totp_asked",      # first step passed, authenticator code asked
    "bad_code",        # wrong second-step code
    "code_expired",    # too many wrong codes or the challenge ran out
    "mail_failed",     # the code could not be sent
    "totp_on",         # two-step sign-in turned on (method "settings")
    "totp_off",        # two-step sign-in turned off (method "settings")
)


# --- history -------------------------------------------------------------------------

_BROWSERS = (("Edg/", "Edge"), ("OPR/", "Opera"), ("YaBrowser/", "Yandex"), ("SamsungBrowser/", "Samsung"),
             ("Firefox/", "Firefox"), ("FxiOS/", "Firefox"), ("CriOS/", "Chrome"), ("Chrome/", "Chrome"),
             ("Version/", "Safari"))


def device_label(ua: str | None) -> str:
    """'Chrome 131, macOS' from a user agent; '' when it says nothing useful."""
    ua = ua or ""
    if not ua:
        return ""
    if re.search(r"bot|crawler|spider|curl|python|httpx|okhttp", ua, re.I):
        name = re.split(r"[/\s]", ua.strip(), maxsplit=1)[0][:30]
        return name or "Bot"
    if "iPhone" in ua:
        os_name = "iPhone"
    elif "iPad" in ua:
        os_name = "iPad"
    elif "Android" in ua:
        os_name = "Android"
    elif "Windows" in ua:
        os_name = "Windows"
    elif "Mac OS X" in ua or "Macintosh" in ua:
        os_name = "macOS"
    elif "CrOS" in ua:
        os_name = "ChromeOS"
    elif "Linux" in ua:
        os_name = "Linux"
    else:
        os_name = ""
    browser = ""
    for marker, name in _BROWSERS:
        m = re.search(re.escape(marker) + r"(\d+)", ua)
        if m:
            browser = f"{name} {m.group(1)}"
            break
    return ", ".join(p for p in (browser, os_name) if p)


def record(db: Database, *, method: str, result: str, ip: str, user_agent: str,
           user_id: int | None = None, email: str = "") -> None:
    """Writes one history row. Never raises: the sign-in itself matters more."""
    try:
        place = geoip.lookup(ip) if ip and ip != "-" else ""
        with db.tx() as c:
            c.execute(
                "INSERT INTO login_events(user_id, email, at, ip, place, user_agent, method, result)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (user_id, (email or "")[:200], now(), (ip or "")[:64], place[:120], (user_agent or "")[:300],
                 method, result))
            if secrets.randbelow(200) == 0:
                c.execute("DELETE FROM login_events WHERE at < ?", (now() - HISTORY_KEEP_DAYS * 86400,))
    except Exception:
        log.exception("sign-in history row not saved (%s %s)", method, result)


def history(db: Database, *, user_id: int | None = None, q: str = "", failed_only: bool = False,
            before_id: int | None = None, limit: int = 100) -> list[dict]:
    where, args = [], []
    if user_id is not None:
        where.append("e.user_id=?"); args.append(user_id)
    if q:
        like = f"%{q.strip().lower()}%"
        where.append("(lower(e.email) LIKE ? OR lower(COALESCE(u.email,'')) LIKE ? OR e.ip LIKE ?)")
        args += [like, like, like]
    if failed_only:
        where.append("e.result NOT IN ('ok','code_sent','totp_asked','totp_on','totp_off')")
    if before_id:
        where.append("e.id < ?"); args.append(before_id)
    sql = ("SELECT e.id, e.user_id, COALESCE(u.email, e.email) AS email, u.name, e.at, e.ip, e.place,"
           " e.user_agent, e.method, e.result FROM login_events e LEFT JOIN users u ON u.id=e.user_id"
           + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY e.id DESC LIMIT ?")
    rows = db.all(sql, [*args, max(1, min(limit, 500))])
    return [{**dict(r), "device": device_label(r["user_agent"])} for r in rows]


# --- authenticator secret -----------------------------------------------------------

def seal(secret: str) -> str:
    """Encrypted with SF_KEY_SECRET when it is set; otherwise stored as is (the server
    must read it back to check codes, so a hash will not do)."""
    enc = security.encrypt_secret(secret)
    return f"enc:{enc}" if enc else f"raw:{secret}"


def unseal(stored: str | None) -> str | None:
    if not stored:
        return None
    if stored.startswith("raw:"):
        return stored[4:]
    if stored.startswith("enc:"):
        return security.decrypt_secret(stored[4:])
    return None


def totp_on(row) -> bool:
    return bool(row["totp_enabled_at"]) and bool(row["totp_secret"])


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def new_recovery_codes() -> tuple[list[str], str]:
    """Codes to show once, and the JSON of their hashes to store."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    codes = ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4))
             for _ in range(RECOVERY_CODES)]
    return codes, json.dumps([_code_hash(c) for c in codes])


def _norm_recovery(code: str) -> str:
    c = re.sub(r"[^a-z0-9]", "", (code or "").lower())
    return f"{c[:4]}-{c[4:]}" if len(c) == 8 else ""


def check_second_factor(db: Database, user_id: int, code: str) -> bool:
    """An authenticator code (each accepted once) or an unused recovery code (then spent)."""
    row = db.one("SELECT totp_secret, totp_enabled_at, totp_last_step, totp_recovery FROM users WHERE id=?",
                 (user_id,))
    if not row or not totp_on(row):
        return False
    secret = unseal(row["totp_secret"])
    if secret:
        step = totp.matching_step(secret, code)
        if step is not None:
            with db.tx() as c:
                cur = c.execute("UPDATE users SET totp_last_step=? WHERE id=? AND totp_last_step < ?",
                                (step, user_id, step))
                return cur.rowcount == 1
    rc = _norm_recovery(code)
    if not rc:
        return False
    with db.tx() as c:
        cur = db.one("SELECT totp_recovery FROM users WHERE id=?", (user_id,))
        try:
            hashes = json.loads(cur["totp_recovery"] or "[]") if cur else []
        except ValueError:
            hashes = []
        h = _code_hash(rc)
        if h not in hashes:
            return False
        hashes.remove(h)
        c.execute("UPDATE users SET totp_recovery=? WHERE id=?", (json.dumps(hashes), user_id))
    log.info("recovery code used user_id=%s, %d left", user_id, len(hashes))
    return True


def recovery_left(row) -> int:
    try:
        return len(json.loads(row["totp_recovery"] or "[]"))
    except ValueError:
        return 0


# --- emailed code after a long absence ---------------------------------------------

def email_days(db: Database) -> int:
    try:
        return max(0, int((db.get_settings().get(EMAIL_DAYS_SETTING) or "0").strip()))
    except ValueError:
        return 0


def can_email(email: str | None) -> bool:
    e = (email or "").strip().lower()
    return "@" in e and not e.endswith(".invalid")


def needs_email_code(db: Database, row, t: int | None = None) -> bool:
    """A password sign-in after `login_email_after_days` days without one."""
    days = email_days(db)
    if days <= 0 or not can_email(row["email"]) or not mailer.configured(db):
        return False
    last = row["last_login_at"] or row["created_at"] or 0
    return (t or now()) - int(last) >= days * 86400


def mask_email(email: str) -> str:
    name, _, domain = (email or "").partition("@")
    if not domain:
        return ""
    shown = name[:2] if len(name) > 3 else name[:1]
    return f"{shown}{'*' * max(3, len(name) - len(shown))}@{domain}"


_EMAIL_TEXT = {
    "uz": ("{brand}: kirish kodi {code}",
           "{brand} hisobingizga kirish uchun kod: {code}\n\n"
           "Kod 10 daqiqa amal qiladi. Uni hech kimga aytmang.\n\n"
           "Agar hozir kirmayotgan bo'lsangiz, parolingizni almashtiring: "
           "parolingiz boshqa birovga ma'lum bo'lgan bo'lishi mumkin."),
    "ru": ("{brand}: код для входа {code}",
           "Код для входа в аккаунт {brand}: {code}\n\n"
           "Код действует 10 минут. Никому его не сообщайте.\n\n"
           "Если вы сейчас не входите, смените пароль: возможно, он известен кому-то ещё."),
    "en": ("{brand}: sign-in code {code}",
           "Your {brand} sign-in code: {code}\n\n"
           "The code is valid for 10 minutes. Do not share it with anyone.\n\n"
           "If you are not signing in right now, change your password: someone else may know it."),
}


def email_message(code: str, lang: str) -> tuple[str, str]:
    subject, body = _EMAIL_TEXT.get(lang, _EMAIL_TEXT["uz"])
    return (subject.format(brand=branding.BRAND_NAME, code=code),
            body.format(brand=branding.BRAND_NAME, code=code))


# --- challenges ----------------------------------------------------------------------

def create_challenge(db: Database, *, user_id: int, kind: str, method: str, remember: bool,
                     password_hash: str | None) -> str:
    token = secrets.token_urlsafe(32)
    t = now()
    with db.tx() as c:
        c.execute("DELETE FROM login_challenges WHERE expires_at < ? OR user_id=?", (t, user_id))
        c.execute(
            "INSERT INTO login_challenges(id, user_id, kind, method, remember, password_hash, created_at, expires_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (security.sha256_hex(token), user_id, kind, method, 1 if remember else 0, password_hash, t,
             t + CHALLENGE_TTL))
    return token


def get_challenge(db: Database, token: str | None):
    if not token:
        return None
    row = db.one("SELECT * FROM login_challenges WHERE id=?", (security.sha256_hex(token),))
    if not row or row["expires_at"] < now():
        return None
    return row


def drop_challenge(db: Database, token: str) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM login_challenges WHERE id=?", (security.sha256_hex(token),))


def issue_email_code(db: Database, token: str) -> str:
    """A fresh code for an email challenge (the old one stops working). Raises ApiError when
    asked again too soon or too often."""
    ch = get_challenge(db, token)
    if ch is None or ch["kind"] != "email":
        raise ApiError(400, "login_step_expired", "Kirish vaqti tugadi. Qaytadan kiring.")
    t = now()
    if ch["sends"] >= MAX_EMAIL_SENDS:
        raise ApiError(429, "code_send_limit", "Kod juda ko'p marta yuborildi. Qaytadan kiring.", "rate_limit_error")
    wait = ch["sent_at"] + RESEND_AFTER - t
    if ch["sends"] and wait > 0:
        raise ApiError(429, "code_resend_wait", f"Yangi kodni {wait} soniyadan keyin so'rang.", "rate_limit_error",
                       {"Retry-After": str(wait)})
    code = str(secrets.randbelow(10 ** 6)).zfill(6)
    with db.tx() as c:
        c.execute("UPDATE login_challenges SET code_hash=?, sends=sends+1, sent_at=?, attempts=0,"
                  " expires_at=? WHERE id=?",
                  (_code_hash(code), t, max(ch["expires_at"], t + EMAIL_CODE_TTL), ch["id"]))
    return code


def check_challenge(db: Database, token: str, code: str):
    """Returns the challenge row when the code is right. A wrong code raises ApiError and
    counts; after MAX_CODE_ATTEMPTS the challenge is deleted."""
    ch = get_challenge(db, token)
    if ch is None:
        raise ApiError(400, "login_step_expired", "Kirish vaqti tugadi. Qaytadan kiring.")
    if ch["kind"] == "totp":
        ok = check_second_factor(db, ch["user_id"], code)
    else:
        digits = "".join(x for x in str(code) if x.isdigit())
        ok = bool(ch["code_hash"]) and len(digits) == 6 and secrets.compare_digest(_code_hash(digits), ch["code_hash"]) \
            and ch["sent_at"] + EMAIL_CODE_TTL >= now()
    if ok:
        drop_challenge(db, token)
        return ch
    with db.tx() as c:
        c.execute("UPDATE login_challenges SET attempts=attempts+1 WHERE id=?", (ch["id"],))
    if ch["attempts"] + 1 >= MAX_CODE_ATTEMPTS:
        drop_challenge(db, token)
        raise ApiError(400, "login_step_expired", "Kod ko'p marta noto'g'ri kiritildi. Qaytadan kiring.")
    raise ApiError(400, "bad_code", "Kod noto'g'ri.")


def wait_seconds(ch) -> int:
    return max(0, ch["sent_at"] + RESEND_AFTER - now()) if ch["sends"] else 0


def pending_user(db: Database, ch):
    return db.one("SELECT id, email, status, password_hash FROM users WHERE id=?", (ch["user_id"],))

