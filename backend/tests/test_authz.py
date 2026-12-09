"""AG-11: role checks and object ownership (IDOR) across the portal API."""
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import cli, password_reset, routes_auth, security

from .conftest import CHAT, CSRF, add_key, add_user, bearer


def login(client, email, password="parol-12345"):
    assert client.post("/portal/auth/login", json={"email": email, "password": password}, headers=CSRF).status_code == 200


def issue_reset_link(env, uid):
    with env.db.tx() as c:
        c.execute("UPDATE users SET telegram_id=? WHERE id=?", (str(uid), uid))
    email = env.db.scalar("SELECT email FROM users WHERE id=?", (uid,))
    _, pending_link = password_reset.create_request(env.db, email, None)
    assert password_reset.check_token(env.db, pending_link) == uid
    return email, pending_link


@pytest.mark.parametrize("method", ["self", "admin", "cli"])
def test_password_change_invalidates_pending_reset_link(env, monkeypatch, method):
    current = security.new_temp_password()
    uid = add_user(env, password=current)
    email, pending_link = issue_reset_link(env, uid)

    new = security.new_temp_password()
    if method == "self":
        login(env.client, email, current)
        result = env.client.post("/portal/auth/password", headers=CSRF, json={"current": current, "new": new})
        assert result.status_code == 200
    elif method == "admin":
        admin_email = f"operator+{email}"
        add_user(env, email=admin_email, role="admin")
        login(env.client, admin_email)
        result = env.client.post(f"/portal/admin/users/{uid}/reset-password", headers=CSRF)
        assert result.status_code == 200
        new = result.json()["temp_password"]
    else:
        monkeypatch.setattr(cli, "from_config", lambda config: env.db)
        assert cli.main(["set-password", "--email", email, "--password", new]) == 0

    stored = env.db.scalar("SELECT password_hash FROM users WHERE id=?", (uid,))
    assert security.verify_password(new, stored)
    assert password_reset.check_token(env.db, pending_link) is None


@pytest.mark.parametrize("action, initial_status", [
    ("suspend", "active"), ("block", "active"), ("archive", "active"),
    ("activate", "suspended"), ("unblock", "blocked"), ("restore", "archived"),
])
def test_admin_status_changes_invalidate_pending_reset_links(env, action, initial_status):
    uid = add_user(env)
    email, pending_link = issue_reset_link(env, uid)
    admin_email = f"operator+{email}"
    add_user(env, email=admin_email, role="admin")
    login(env.client, admin_email)
    # Cover pending rows from accounts deactivated before reset links were revoked.
    if initial_status != "active":
        with env.db.tx() as c:
            c.execute("UPDATE users SET status=? WHERE id=?", (initial_status, uid))

    path = f"/portal/admin/users/{uid}"
    if action in ("suspend", "activate"):
        result = env.client.patch(path, headers=CSRF, json={"status": "suspended" if action == "suspend" else "active"})
    else:
        result = env.client.post(f"{path}/{action}", headers=CSRF)

    assert result.status_code == 200
    assert password_reset.check_token(env.db, pending_link) is None


def test_renaming_user_preserves_latest_account_status(env, monkeypatch):
    uid = add_user(env)
    email = env.db.scalar("SELECT email FROM users WHERE id=?", (uid,))
    admin_email = f"operator+{email}"
    add_user(env, email=admin_email, role="admin")
    login(env.client, admin_email)
    tx = env.db.tx

    @contextmanager
    def after_block():
        with tx() as c:
            c.execute("UPDATE users SET status='blocked' WHERE id=?", (uid,))
            yield c

    monkeypatch.setattr(env.db, "tx", after_block)
    result = env.client.patch(f"/portal/admin/users/{uid}", headers=CSRF, json={"name": "Updated"})

    assert result.status_code == 200
    assert result.json()["item"]["status"] == "blocked"


@pytest.mark.parametrize("bucket, limit_name", [("ip", "MAX_FAILS_PER_IP"), ("email", "MAX_FAILS_PER_EMAIL")])
def test_pending_login_uses_the_failure_budget(env, monkeypatch, bucket, limit_name):
    monkeypatch.setattr(routes_auth, limit_name, 1)
    uid = add_user(env)
    email = env.db.scalar("SELECT email FROM users WHERE id=?", (uid,))
    client = env.client
    key = (bucket, "testclient" if bucket == "ip" else email)
    limiter = env.app.state.auth_limiter
    started, release = Event(), Event()

    def verify_password(*args):
        if not started.is_set():
            started.set()
            assert release.wait(5)
        return False

    monkeypatch.setattr(security, "verify_password", verify_password)
    body = {"email": email, "password": security.new_temp_password()}
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, "/portal/auth/login", headers=CSRF, json=body)
        try:
            assert started.wait(5)
            assert limiter.count(key) == 0
            busy = client.post("/portal/auth/login", headers=CSRF, json=body)
            assert busy.status_code == 429 and busy.headers["Retry-After"] == "1"
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 401

    assert limiter.count(key) == 1
    limited = client.post("/portal/auth/login", headers=CSRF, json=body)
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 1


def all_routes(routes):
    """APIRoutes, also inside included routers (newer FastAPI wraps them)."""
    for r in routes:
        if isinstance(r, APIRoute):
            yield r
        inner = getattr(r, "original_router", None)     # fastapi's _IncludedRouter
        if inner is not None:
            yield from all_routes(inner.routes)


def admin_routes(app):
    for r in all_routes(app.routes):
        if r.path.startswith("/portal/admin"):
            for method in r.methods - {"HEAD", "OPTIONS"}:
                yield method, re.sub(r"\{[^}]+\}", "1", r.path)


def test_every_admin_route_refuses_normal_users_and_anonymous(env):
    add_user(env, "user@test.uz")
    user = TestClient(env.app)
    login(user, "user@test.uz")
    anon = TestClient(env.app)
    routes = sorted(set(admin_routes(env.app)))
    assert len(routes) > 30                      # the check really covers the admin surface
    for method, path in routes:
        r = user.request(method, path, headers=CSRF, json={})
        assert r.status_code == 403, (method, path, r.status_code)
        r = anon.request(method, path, headers=CSRF, json={})
        assert r.status_code == 401, (method, path, r.status_code)


def test_state_changing_portal_routes_need_the_csrf_header(env):
    add_user(env, "user@test.uz")
    user = TestClient(env.app)
    login(user, "user@test.uz")
    r = user.post("/portal/keys", json={"name": "x"})          # no X-SF-CSRF
    assert r.status_code in (400, 403)
    assert user.post("/portal/keys", json={"name": "x"}, headers=CSRF).status_code == 200


def test_user_cannot_touch_another_users_keys(env):
    a = add_user(env, "a@test.uz")
    add_user(env, "b@test.uz")
    _, key_a = add_key(env, a)
    b = TestClient(env.app)
    login(b, "b@test.uz")
    assert b.patch(f"/portal/keys/{key_a}", json={"name": "stolen"}, headers=CSRF).status_code == 404
    assert b.post(f"/portal/keys/{key_a}/revoke", headers=CSRF).status_code == 404
    assert env.db.one("SELECT name, status FROM api_keys WHERE id=?", (key_a,))["status"] == "active"
    assert all(k["id"] != key_a for k in b.get("/portal/keys").json()["items"])


def test_user_cannot_read_another_users_usage_or_ledger(env):
    a = add_user(env, "a@test.uz", balance_som=1000)
    add_user(env, "b@test.uz")
    raw_a, key_a = add_key(env, a)
    assert env.client.post("/v1/chat/completions", json=CHAT, headers=bearer(raw_a)).status_code == 200
    b = TestClient(env.app)
    login(b, "b@test.uz")
    assert b.get("/portal/usage", params={"key_id": key_a}).json()["items"] == []
    assert b.get("/portal/usage").json()["items"] == []
    assert b.get("/portal/ledger").json()["items"] == []
    assert b.get("/portal/account/summary").json()["balance"] == 0


def test_logout_invalidates_the_session(env):
    add_user(env, "user@test.uz")
    c = TestClient(env.app)
    login(c, "user@test.uz")
    cookie = c.cookies.get("sf_session") or next(iter(c.cookies.values()))
    assert c.post("/portal/auth/logout", headers=CSRF).status_code == 200
    replay = TestClient(env.app)
    replay.cookies.set("sf_session", cookie)
    assert replay.get("/portal/auth/me").json()["user"] is None


def test_api_key_of_another_user_is_its_own_principal(env):
    """An API key only ever acts for its owner: B's key spends B's balance, not A's."""
    a = add_user(env, "a@test.uz", balance_som=100)
    b = add_user(env, "b@test.uz")
    raw_b, _ = add_key(env, b)
    r = env.client.post("/v1/chat/completions", json=CHAT, headers=bearer(raw_b))
    assert r.status_code == 402
    assert env.db.scalar("SELECT balance FROM wallets WHERE user_id=?", (a,)) == 100 * 1_000_000


def test_archive_hides_the_account_and_revokes_its_keys(env):
    """Accounts are archived, never deleted: the ledger behind them has to stay."""
    admin_mail = "arxiv-admin@test.uz"
    add_user(env, email=admin_mail, role="admin")
    uid = add_user(env, email="arxiv@test.uz")
    add_key(env, uid)
    login(env.client, admin_mail)

    def emails(query=""):
        return [u["email"] for u in env.client.get("/portal/admin/users" + query).json()["items"]]

    assert "arxiv@test.uz" in emails()

    assert env.client.post(f"/portal/admin/users/{uid}/archive", headers=CSRF).status_code == 200
    assert "arxiv@test.uz" not in emails()                     # gone from the list
    arch = env.client.get("/portal/admin/users?archived=1").json()["items"]
    assert [u["email"] for u in arch] == ["arxiv@test.uz"]
    assert arch[0]["active_keys"] == 0                         # its keys were revoked

    # the row itself survives, and archiving twice is refused
    assert env.client.get(f"/portal/admin/users/{uid}").status_code == 200
    assert env.client.post(f"/portal/admin/users/{uid}/archive", headers=CSRF).status_code == 400

    assert env.client.post(f"/portal/admin/users/{uid}/restore", headers=CSRF).status_code == 200
    assert "arxiv@test.uz" in emails()


def test_block_shuts_the_account_out_and_keeps_it_listed(env):
    """Owner's call 2026-12-05: a separate Block next to Pause — no sign-in, no API, keys revoked."""
    add_user(env, email="blok-admin@test.uz", role="admin")
    uid = add_user(env, email="blok@test.uz")
    raw, _ = add_key(env, uid)
    user = TestClient(env.app)
    login(user, "blok@test.uz")
    assert user.get("/portal/auth/me").json()["user"]["email"] == "blok@test.uz"
    login(env.client, "blok-admin@test.uz")

    assert env.client.post(f"/portal/admin/users/{uid}/block", headers=CSRF).status_code == 200
    row = next(u for u in env.client.get("/portal/admin/users").json()["items"] if u["email"] == "blok@test.uz")
    assert row["status"] == "blocked" and row["active_keys"] == 0     # still listed, keys revoked
    assert user.get("/portal/auth/me").json()["user"] is None              # its session is gone
    r = user.post("/portal/auth/login", json={"email": "blok@test.uz", "password": "parol-12345"}, headers=CSRF)
    assert r.status_code == 403 and r.json()["error"]["code"] == "account_blocked"
    assert env.client.post("/v1/chat/completions", headers=bearer(raw), json={"model": "m", "messages": CHAT}).status_code in (401, 403)
    assert env.client.post(f"/portal/admin/users/{uid}/block", headers=CSRF).status_code == 400

    admin_id = next(u["id"] for u in env.client.get("/portal/admin/users").json()["items"] if u["email"] == "blok-admin@test.uz")
    assert env.client.post(f"/portal/admin/users/{admin_id}/block", headers=CSRF).status_code == 400   # not oneself

    assert env.client.post(f"/portal/admin/users/{uid}/unblock", headers=CSRF).status_code == 200
    login(user, "blok@test.uz")
    assert env.client.post(f"/portal/admin/users/{uid}/unblock", headers=CSRF).status_code == 400


def test_v1_speaks_english_while_the_panel_stays_uzbek(env):
    """/v1 is read by other people's programs; the panel is read by its Uzbek operators."""
    uid = add_user(env, email="til@test.uz")
    raw, _ = add_key(env, uid)

    # unknown model: the API answers in English, with the code a client branches on
    r = env.client.post("/v1/chat/completions", headers=bearer(raw),
                        json={"model": "yo-q-model", "messages": [{"role": "user", "content": "salom"}]})
    err = r.json()["error"]
    assert r.status_code == 404 and err["code"] == "model_not_found"
    assert err["message"].startswith("The model `yo-q-model` does not exist")
    assert err["message"].isascii()

    # no key at all
    r = env.client.post("/v1/chat/completions", json={"model": "model-1.0", "messages": []})
    assert r.json()["error"]["message"].isascii()

    # the panel keeps its Uzbek wording
    login(env.client, "til@test.uz")
    r = env.client.get("/portal/keys/999999/reveal")
    assert r.status_code == 404 and r.json()["error"]["message"] == "Kalit topilmadi."


def test_revoked_key_cannot_be_revealed(env, monkeypatch):
    from app import security

    uid = add_user(env)
    _, key_id = add_key(env, uid)
    email = env.db.scalar("SELECT email FROM users WHERE id=?", (uid,))
    login(env.client, email)
    monkeypatch.setattr(security, "decrypt_secret", lambda encrypted: "fixture-value")
    path = f"/portal/keys/{key_id}/reveal"
    assert env.client.get(path).json()["key"] == "fixture-value"
    assert env.client.post(f"/portal/keys/{key_id}/revoke", headers=CSRF).status_code == 200
    assert env.client.get(path).status_code == 404


def test_wrong_current_password_uses_a_translated_code(env):
    """`wrong_password` had no api.err entry, so English and Russian pages showed the Uzbek text."""
    import pathlib
    current = security.new_temp_password()
    uid = add_user(env, password=current)
    email = env.db.scalar("SELECT email FROM users WHERE id=?", (uid,))
    login(env.client, email, current)
    r = env.client.post("/portal/auth/password", headers=CSRF, json={"current": "notogri-parol", "new": "yangi-parol-123"})
    assert r.status_code == 400
    code = r.json()["error"]["code"]
    i18n = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n"
    for lang in ("en", "ru"):
        assert f'"api.err.{code}"' in (i18n / f"{lang}-extra.js").read_text(encoding="utf-8")
