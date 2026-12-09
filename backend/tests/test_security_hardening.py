"""Security audit 2026-12-09: the fixes that came out of it.

- Image and file links that point into a private network are refused before any provider sees
  them (a provider inside our network could be made to read them).
- The console page carries a Content-Security-Policy.
- Admin changes to roles, passwords, top-ups and settings leave an admin_audit row.
- A signed-in session cannot guess the current password without limit.
- Password-reset messages to one address are capped, and sent after the answer.
"""
import asyncio

import pytest

from app import link_guard
from .conftest import CHAT, CSRF, add_key, add_user, bearer


def _with_image(url):
    return {**CHAT, "messages": [{"role": "user", "content": [
        {"type": "text", "text": "Bu nima?"},
        {"type": "image_url", "image_url": {"url": url}},
    ]}]}


@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/",      # cloud metadata
    "http://127.0.0.1:8080/v1/models",              # a service on the host
    "http://[::1]/a.png",
    "http://10.0.0.5/a.png",
    "//192.168.1.10/a.png",
    "http://localhost/a.png",
    "http://0x7f000001/a.png",                       # 127.0.0.1 written as one number
])
def test_a_link_into_a_private_network_never_reaches_a_provider(env, url):
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/chat/completions", json=_with_image(url), headers=bearer(key))
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_image_url"


def test_links_are_found_wherever_a_part_keeps_them():
    body = {"messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "https://a.example/1.png"}},
        {"type": "input_image", "image_url": "https://a.example/2.png"},
        {"type": "file", "file": {"file_data": "data:application/pdf;base64,AAAA"}},
        {"type": "document", "source": {"type": "url", "url": "https://a.example/3.pdf"}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        {"type": "text", "text": "http://10.0.0.1/not-an-attachment"},
    ]}]}
    assert link_guard.attachment_links(body) == [
        "https://a.example/1.png", "https://a.example/2.png", "https://a.example/3.pdf"]


def test_public_addresses_and_inline_pictures_pass():
    asyncio.run(link_guard.check_links({"messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "https://8.8.8.8/a.png"}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]}]}))


def test_the_console_page_carries_a_content_security_policy(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app import main

    (tmp_path / "index.html").write_text("<title>AI Gateway</title>")
    app = FastAPI()
    main._mount_spa(app, tmp_path)
    csp = TestClient(app).get("/app/keys").headers["content-security-policy"]
    assert "object-src 'none'" in csp and "frame-ancestors 'none'" in csp
    script = next(d for d in csp.split("; ") if d.startswith("script-src"))
    assert "'unsafe-inline'" not in script and " https: " not in script + " "


def _login(client, email):
    assert client.post("/portal/auth/login", json={"email": email, "password": "parol-12345"},
                       headers=CSRF).status_code == 200


def _audit(env):
    return [(r["action"], r["target"], r["detail"]) for r in
            env.db.all("SELECT action, target, detail FROM admin_audit ORDER BY id")]


def test_admin_changes_leave_an_audit_row(env):
    add_user(env, "boss@test.uz", role="admin")
    uid = add_user(env, "user@test.uz")
    _login(env.client, "boss@test.uz")

    assert env.client.patch(f"/portal/admin/users/{uid}", json={"role": "admin"}, headers=CSRF).status_code == 200
    assert env.client.post(f"/portal/admin/users/{uid}/reset-password", headers=CSRF).status_code == 200
    assert env.client.put("/portal/admin/settings", json={"payment_info": "Karta: 8600"},
                          headers=CSRF).status_code == 200

    rows = _audit(env)
    assert ("user_update", f"user:{uid}", "role: user -> admin") in rows
    assert ("user_password_reset", f"user:{uid}", "") in rows
    assert ("settings_update", "settings", "payment_info") in rows


def test_a_session_cannot_guess_the_current_password_without_limit(env):
    add_user(env, "a@test.uz")
    _login(env.client, "a@test.uz")
    codes = [env.client.post("/portal/auth/password", json={"current": f"wrong-{i}-pass", "new": "yangi-parol-123"},
                             headers=CSRF).status_code for i in range(11)]
    assert codes[:10] == [400] * 10
    assert codes[10] == 429


def test_reset_messages_to_one_address_are_capped(env, monkeypatch):
    uid = add_user(env, "tg@test.uz")
    with env.db.tx() as c:
        c.execute("UPDATE users SET telegram_id='4242' WHERE id=?", (uid,))
    env.db.set_setting("telegram_login_token", "login-bot")
    env.db.set_setting("site_base_url", "https://site.test")
    posted = []

    class Resp:
        status_code = 200

    async def fake_post(url, json):
        posted.append(json["chat_id"])
        return Resp()

    monkeypatch.setattr(env.client.app.state.notify_http, "post", fake_post)
    for _ in range(5):
        r = env.client.post("/portal/auth/password/forgot", json={"email": "tg@test.uz"}, headers=CSRF)
        assert r.status_code == 200
    assert len(posted) == 3
