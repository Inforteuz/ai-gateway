"""Sign-in history, two-step sign-in and emailed codes after a long absence (login_guard.py)."""
from __future__ import annotations

import time

import pytest

from app import login_guard, mailer, totp
from .conftest import add_user

CSRF = {"X-SF-CSRF": "1"}
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}


def _login(client, email, password="parol-12345", **extra):
    return client.post("/portal/auth/login", headers={**CSRF, **UA},
                       json={"email": email, "password": password, **extra})


def _me(client):
    return client.get("/portal/auth/me").json()["user"]


def _enable_totp(env, email="a@test.uz"):
    assert _login(env.client, email).json()["user"]
    setup = env.client.post("/portal/account/security/2fa/setup", headers=CSRF, json={"password": "parol-12345"}).json()
    assert setup["uri"].startswith("otpauth://totp/") and "<svg" in setup["qr_svg"]
    r = env.client.post("/portal/account/security/2fa/enable", headers=CSRF,
                        json={"code": totp.code_at(setup["secret"])})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["totp"] and len(body["recovery_codes"]) == login_guard.RECOVERY_CODES
    env.client.post("/portal/auth/logout", headers=CSRF)
    return setup["secret"], body["recovery_codes"]


def _next_step_code(secret):
    """A code for a step after the one already used (codes are accepted once)."""
    return totp.code_at(secret, time.time() + totp.STEP)


# --- totp -----------------------------------------------------------------------------

def test_totp_matches_the_rfc_vector():
    # RFC 6238 appendix B, SHA-1, T=59 -> 94287082 (8 digits); the last six are ours.
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert totp.code_at(secret, 59) == "287082"
    assert totp.matching_step(secret, "287 082", 59) == 1
    assert totp.matching_step(secret, "000000", 59) is None


def test_device_label():
    assert login_guard.device_label(UA["User-Agent"]) == "Chrome 131, macOS"
    assert login_guard.device_label("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile Safari/604.1") \
        == "Safari 18, iPhone"
    assert login_guard.device_label("") == ""


# --- history --------------------------------------------------------------------------

def test_history_records_success_and_failures(env):
    uid = add_user(env)
    assert _login(env.client, "a@test.uz", "wrong-pass").status_code == 401
    assert _login(env.client, "nobody@test.uz", "wrong-pass").status_code == 401
    assert _login(env.client, "a@test.uz").status_code == 200
    rows = login_guard.history(env.db)
    assert [r["result"] for r in rows] == ["ok", "no_account", "bad_password"]
    assert rows[0]["user_id"] == uid and rows[0]["device"] == "Chrome 131, macOS" and rows[0]["method"] == "password"
    assert rows[1]["user_id"] is None and rows[1]["email"] == "nobody@test.uz"
    assert [r["result"] for r in login_guard.history(env.db, failed_only=True)] == ["no_account", "bad_password"]


def test_admin_sees_history_and_users_cannot(env):
    add_user(env, "boss@test.uz", role="admin")
    uid = add_user(env)
    assert _login(env.client, "a@test.uz").status_code == 200
    assert env.client.get("/portal/admin/logins").status_code == 403
    env.client.post("/portal/auth/logout", headers=CSRF)
    assert _login(env.client, "boss@test.uz").status_code == 200
    items = env.client.get("/portal/admin/logins", params={"q": "a@test"}).json()["items"]
    assert [i["email"] for i in items] == ["a@test.uz"]
    detail = env.client.get(f"/portal/admin/users/{uid}").json()
    assert detail["logins"][0]["result"] == "ok" and detail["totp"] == {"on": False, "enabled_at": None, "recovery_left": 0}


# --- two-step sign-in -----------------------------------------------------------------

def test_totp_is_asked_and_a_code_works_once(env):
    add_user(env)
    secret, _ = _enable_totp(env)
    r = _login(env.client, "a@test.uz")
    assert r.status_code == 200 and r.json()["user"] is None and r.json()["step"]["kind"] == "totp"
    assert _me(env.client) is None
    assert env.client.get("/portal/auth/login/step").json()["step"]["kind"] == "totp"
    bad = env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": "000000"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "bad_code"
    code = _next_step_code(secret)
    ok = env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": code})
    assert ok.status_code == 200, ok.text
    assert _me(env.client)["email"] == "a@test.uz"
    env.client.post("/portal/auth/logout", headers=CSRF)
    _login(env.client, "a@test.uz")
    replay = env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": code})
    assert replay.status_code == 400
    results = [r["result"] for r in login_guard.history(env.db)]
    assert "totp_asked" in results and "bad_code" in results


def test_recovery_code_works_once(env):
    add_user(env)
    _, codes = _enable_totp(env)
    _login(env.client, "a@test.uz")
    assert env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": codes[0].upper()}).status_code == 200
    env.client.post("/portal/auth/logout", headers=CSRF)
    _login(env.client, "a@test.uz")
    assert env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": codes[0]}).status_code == 400


def test_five_wrong_codes_end_the_challenge(env):
    add_user(env)
    secret, _ = _enable_totp(env)
    _login(env.client, "a@test.uz")
    for _ in range(login_guard.MAX_CODE_ATTEMPTS - 1):
        assert env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": "000000"}).json()["error"]["code"] == "bad_code"
    last = env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": "000000"})
    assert last.json()["error"]["code"] == "login_step_expired"
    late = env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": _next_step_code(secret)})
    assert late.json()["error"]["code"] == "login_step_expired" and _me(env.client) is None


def test_password_change_voids_a_pending_challenge(env):
    uid = add_user(env)
    secret, _ = _enable_totp(env)
    _login(env.client, "a@test.uz")
    with env.db.tx() as c:
        c.execute("UPDATE users SET password_hash='x' WHERE id=?", (uid,))
    r = env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": _next_step_code(secret)})
    assert r.status_code == 401 and _me(env.client) is None


def test_disable_needs_a_code_and_admin_can_reset(env):
    add_user(env, "boss@test.uz", role="admin")
    uid = add_user(env)
    secret, _ = _enable_totp(env)
    _login(env.client, "a@test.uz")
    env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": _next_step_code(secret)})
    assert env.client.post("/portal/account/security/2fa/disable", headers=CSRF, json={"code": "000000"}).status_code == 400
    assert env.client.get("/portal/account/security").json()["totp"] is True
    env.client.post("/portal/auth/logout", headers=CSRF)
    _login(env.client, "boss@test.uz")
    assert env.client.post(f"/portal/admin/users/{uid}/2fa/disable", headers=CSRF).status_code == 200
    env.client.post("/portal/auth/logout", headers=CSRF)
    assert _login(env.client, "a@test.uz").json()["user"]["email"] == "a@test.uz"


def test_oauth_sign_in_with_totp_goes_to_the_code_page(env):
    from app import routes_auth
    from starlette.requests import Request

    uid = add_user(env)
    _enable_totp(env)
    scope = {"type": "http", "method": "GET", "path": "/", "headers": [], "client": ("1.2.3.4", 1), "app": env.app}
    resp = routes_auth._oauth_done(Request(scope), env.db, uid, "google")
    assert resp.headers["location"] == "/login?step=1"
    assert login_guard.CHALLENGE_COOKIE in resp.headers["set-cookie"]
    assert "sf_session" not in resp.headers.get("set-cookie", "")


# --- emailed code after a long absence --------------------------------------------------

@pytest.fixture
def outbox(env, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "configured", lambda db: True)
    monkeypatch.setattr(mailer, "send", lambda db, to, subject, text: sent.append((to, subject, text)))
    return sent


def _away(env, uid, days):
    with env.db.tx() as c:
        c.execute("UPDATE users SET last_login_at=? WHERE id=?", (int(time.time()) - days * 86400, uid))


def test_email_code_after_three_days(env, outbox):
    uid = add_user(env, "a@gmail.com")
    _away(env, uid, 4)
    r = _login(env.client, "a@gmail.com", lang="ru")
    assert r.json()["user"] is None and r.json()["step"] == {"kind": "email", "email": "a***@gmail.com", "resend_in": 60}
    assert len(outbox) == 1 and outbox[0][0] == "a@gmail.com" and "код" in outbox[0][1]
    code = outbox[0][1].rsplit(" ", 1)[1]
    assert env.client.post("/portal/auth/login/resend", headers=CSRF, json={}).status_code == 429
    ok = env.client.post("/portal/auth/login/verify", headers=CSRF, json={"code": code})
    assert ok.status_code == 200 and _me(env.client)["email"] == "a@gmail.com"
    # Signed in just now: the next sign-in needs no code.
    env.client.post("/portal/auth/logout", headers=CSRF)
    assert _login(env.client, "a@gmail.com").json()["user"]["email"] == "a@gmail.com"
    assert len(outbox) == 1


def test_no_email_code_when_recent_or_mail_not_set_up(env, monkeypatch):
    uid = add_user(env, "a@gmail.com")
    _away(env, uid, 2)
    assert _login(env.client, "a@gmail.com").json()["user"]
    env.client.post("/portal/auth/logout", headers=CSRF)
    _away(env, uid, 30)
    # Mail sender not set up: the check is skipped rather than locking everyone out.
    assert not mailer.configured(env.db)
    assert _login(env.client, "a@gmail.com").json()["user"]


def test_mail_failure_is_reported_and_no_session(env, monkeypatch):
    uid = add_user(env, "a@gmail.com")
    _away(env, uid, 5)
    monkeypatch.setattr(mailer, "configured", lambda db: True)

    def boom(*a, **k):
        raise mailer.MailError("down")
    monkeypatch.setattr(mailer, "send", boom)
    r = _login(env.client, "a@gmail.com")
    assert r.status_code == 503 and r.json()["error"]["code"] == "code_not_sent" and _me(env.client) is None
    assert login_guard.history(env.db)[0]["result"] == "mail_failed"


def test_totp_wins_over_the_email_code(env, outbox):
    uid = add_user(env, "a@gmail.com")
    _enable_totp(env, "a@gmail.com")
    _away(env, uid, 10)
    assert _login(env.client, "a@gmail.com").json()["step"]["kind"] == "totp"
    assert outbox == []


def test_smtp_password_is_write_only(env):
    add_user(env, "boss@test.uz", role="admin")
    _login(env.client, "boss@test.uz")
    r = env.client.put("/portal/admin/settings", headers=CSRF,
                       json={"smtp_user": "bot@gmail.com", "smtp_password": "abcd efgh ijkl mnop"})
    assert r.status_code == 200, r.text
    s = env.client.get("/portal/admin/settings").json()
    assert s["smtp_password_set"] and s["mail_ready"] and "smtp_password" not in s
    assert env.db.get_settings()["smtp_password"] == "abcdefghijklmnop"
    env.client.put("/portal/admin/settings", headers=CSRF, json={"smtp_password": ""})
    assert env.db.get_settings()["smtp_password"] == "abcdefghijklmnop"


def test_admin_changes_email_and_tests_mail_to_any_address(env, outbox):
    add_user(env, "boss@test.uz", role="admin")
    uid = add_user(env, "old@test.uz")
    other = add_user(env, "taken@test.uz")
    _login(env.client, "boss@test.uz")
    assert env.client.patch(f"/portal/admin/users/{uid}", headers=CSRF, json={"email": "Taken@test.uz"}).status_code == 409
    assert env.client.patch(f"/portal/admin/users/{uid}", headers=CSRF, json={"email": "New@Gmail.com"}).status_code == 200
    assert env.db.scalar("SELECT email FROM users WHERE id=?", (uid,)) == "new@gmail.com"
    assert env.db.scalar("SELECT email FROM users WHERE id=?", (other,)) == "taken@test.uz"
    r = env.client.post("/portal/admin/settings/mail-test", headers=CSRF, json={"to": "owner@gmail.com"})
    assert r.status_code == 200 and r.json()["to"] == "owner@gmail.com" and outbox[-1][0] == "owner@gmail.com"
    r = env.client.post("/portal/admin/settings/mail-test", headers=CSRF, json={})
    assert r.json()["to"] == "boss@test.uz"


# --- turning two-step sign-in on needs the password (security audit 2026-12-09) --------------------------------

def test_totp_setup_asks_for_the_current_password(env):
    add_user(env, "a@test.uz")
    assert _login(env.client, "a@test.uz").json()["user"]
    url = "/portal/account/security/2fa/setup"
    r = env.client.post(url, headers=CSRF)
    assert r.status_code == 400 and r.json()["error"]["code"] == "password_required"
    r = env.client.post(url, headers=CSRF, json={"password": "notogri-parol"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "password_mismatch"
    assert env.db.scalar("SELECT totp_pending FROM users WHERE email='a@test.uz'", default=None) is None
    r = env.client.post(url, headers=CSRF, json={"password": "parol-12345"})
    assert r.status_code == 200 and r.json()["secret"]


def test_totp_setup_password_tries_are_limited(env):
    from app.routes_security import MAX_SETUP_PASSWORD_TRIES
    add_user(env, "a@test.uz")
    assert _login(env.client, "a@test.uz").json()["user"]
    url = "/portal/account/security/2fa/setup"
    codes = [env.client.post(url, headers=CSRF, json={"password": "notogri"}).status_code
             for _ in range(MAX_SETUP_PASSWORD_TRIES + 1)]
    assert codes[:-1] == [400] * MAX_SETUP_PASSWORD_TRIES and codes[-1] == 429
    r = env.client.post(url, headers=CSRF, json={"password": "parol-12345"})
    assert r.status_code == 429     # the right password waits out the window too


def test_totp_setup_without_a_password_on_the_account(env):
    """Google / Telegram accounts have no password to ask for."""
    uid = add_user(env, "a@test.uz")
    assert _login(env.client, "a@test.uz").json()["user"]
    with env.db.tx() as c:
        c.execute("UPDATE users SET password_hash='' WHERE id=?", (uid,))
    r = env.client.post("/portal/account/security/2fa/setup", headers=CSRF)
    assert r.status_code == 200 and r.json()["secret"]
