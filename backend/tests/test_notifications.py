from .conftest import CSRF, add_user


def login(client, email, password="parol-12345"):
    r = client.post("/portal/auth/login", json={"email": email, "password": password}, headers=CSRF)
    assert r.status_code == 200, r.text


def send(env, **kw):
    body = {"kind": "news", "title": {"uz": "Yangilik", "ru": "Новость", "en": "News"},
            "body": {"uz": "Matn", "ru": "Текст", "en": "Text"}, **kw}
    return env.client.post("/portal/admin/notifications", json=body, headers=CSRF)


def setup_users(env):
    admin = add_user(env, "boss@test.uz", role="admin")
    alice = add_user(env, "alice@test.uz")
    bob = add_user(env, "bob@test.uz")
    # every account exists well before the notifications below
    with env.db.tx() as c:
        c.execute("UPDATE users SET created_at = created_at - 3600")
    return admin, alice, bob


def test_broadcast_reaches_everyone_and_read_is_per_user(env):
    setup_users(env)
    login(env.client, "boss@test.uz")
    r = send(env, kind="new_model")
    assert r.status_code == 200, r.text
    nid = r.json()["id"]
    assert r.json()["audience"] == "all" and r.json()["title"]["ru"] == "Новость"

    login(env.client, "alice@test.uz")
    assert env.client.get("/portal/account/notifications/unread").json() == {"unread": 1}
    got = env.client.get("/portal/account/notifications").json()
    assert got["unread"] == 1
    assert [(i["id"], i["kind"], i["read"]) for i in got["items"]] == [(nid, "new_model", False)]
    assert got["items"][0]["body"] == {"ru": "Текст", "uz": "Matn", "en": "Text"}

    assert env.client.post("/portal/account/notifications/read", json={"ids": [nid]}, headers=CSRF).json() == {"unread": 0}
    assert env.client.get("/portal/account/notifications").json()["items"][0]["read"] is True
    # marking twice is harmless
    assert env.client.post("/portal/account/notifications/read", json={"ids": [nid]}, headers=CSRF).json() == {"unread": 0}

    login(env.client, "bob@test.uz")
    assert env.client.get("/portal/account/notifications/unread").json() == {"unread": 1}

    login(env.client, "boss@test.uz")
    items = env.client.get("/portal/admin/notifications").json()["items"]
    assert items[0]["read_count"] == 1 and items[0]["target_count"] == 0


def test_targeted_notification_reaches_only_chosen_users(env):
    setup_users(env)
    login(env.client, "boss@test.uz")
    r = send(env, kind="price_change", audience="users", emails=["Alice@Test.uz", " alice@test.uz "])
    assert r.status_code == 200, r.text
    assert r.json()["targets"] == ["alice@test.uz"] and r.json()["target_count"] == 1
    hidden = r.json()["id"]

    login(env.client, "bob@test.uz")
    assert env.client.get("/portal/account/notifications").json() == {"items": [], "unread": 0}
    # bob cannot mark a notification he was not sent
    env.client.post("/portal/account/notifications/read", json={"ids": [hidden]}, headers=CSRF)
    assert env.db.scalar("SELECT COUNT(*) FROM notification_reads") == 0

    login(env.client, "alice@test.uz")
    assert env.client.get("/portal/account/notifications/unread").json() == {"unread": 1}
    assert env.client.post("/portal/account/notifications/read", json={"all": True}, headers=CSRF).json() == {"unread": 0}


def test_new_account_does_not_get_older_broadcasts(env):
    setup_users(env)
    login(env.client, "boss@test.uz")
    nid = send(env).json()["id"]
    with env.db.tx() as c:
        c.execute("UPDATE notifications SET created_at = created_at - 7200 WHERE id = ?", (nid,))
    add_user(env, "late@test.uz")
    login(env.client, "late@test.uz")
    assert env.client.get("/portal/account/notifications").json()["items"] == []
    login(env.client, "boss@test.uz")
    assert env.client.get("/portal/admin/notifications").json()["items"][0]["id"] == nid


def test_validation(env):
    setup_users(env)
    login(env.client, "boss@test.uz")
    assert send(env, kind="sale").status_code == 422
    assert send(env, title={}, body={}).json()["error"]["code"] == "title_required"
    # a text without a title in the same language
    assert send(env, title={"uz": "Sarlavha"}, body={"ru": "Текст"}).json()["error"]["code"] == "title_required"
    assert send(env, title={"en": "x" * 141}, body={}).json()["error"]["code"] == "title_too_long"
    assert send(env, audience="users", emails=[]).json()["error"]["code"] == "no_recipients"
    r = send(env, audience="users", emails=["alice@test.uz", "ghost@test.uz"])
    assert r.status_code == 400 and r.json()["error"]["code"] == "unknown_recipients"
    assert "ghost@test.uz" in r.json()["error"]["message"]
    # one language is enough
    ok = send(env, title={"uz": "Faqat o'zbekcha"}, body={})
    assert ok.status_code == 200 and ok.json()["title"] == {"ru": "", "uz": "Faqat o'zbekcha", "en": ""}
    assert env.db.scalar("SELECT COUNT(*) FROM notifications") == 1


def test_delete_removes_it_for_everyone(env):
    setup_users(env)
    login(env.client, "boss@test.uz")
    nid = send(env).json()["id"]
    login(env.client, "alice@test.uz")
    env.client.post("/portal/account/notifications/read", json={"all": True}, headers=CSRF)

    login(env.client, "boss@test.uz")
    assert env.client.delete(f"/portal/admin/notifications/{nid}", headers=CSRF).json() == {"ok": True}
    assert env.client.delete(f"/portal/admin/notifications/{nid}", headers=CSRF).status_code == 404
    assert env.db.scalar("SELECT COUNT(*) FROM notification_reads") == 0
    actions = [r["action"] for r in env.db.all("SELECT action FROM admin_audit ORDER BY id")]
    assert actions == ["notification_create", "notification_delete"]

    login(env.client, "alice@test.uz")
    assert env.client.get("/portal/account/notifications").json() == {"items": [], "unread": 0}


def test_access_rules(env):
    setup_users(env)
    assert env.client.get("/portal/account/notifications").status_code == 401
    login(env.client, "alice@test.uz")
    assert env.client.get("/portal/admin/notifications").status_code == 403
    assert send(env).status_code == 403
    login(env.client, "boss@test.uz")
    # state-changing calls need the CSRF header
    body = {"kind": "news", "title": {"uz": "x"}}
    assert env.client.post("/portal/admin/notifications", json=body).status_code == 403
    assert env.client.post("/portal/account/notifications/read", json={"all": True}).status_code == 403


def test_cursor_reaches_old_unread_and_mark_all_clears_off_page_badge(env):
    admin, reader, _ = setup_users(env)
    admin_email = env.db.scalar("SELECT email FROM users WHERE id=?", (admin,))
    reader_email = env.db.scalar("SELECT email FROM users WHERE id=?", (reader,))
    login(env.client, admin_email)
    created = [send(env).json()["id"] for _ in range(51)]
    # These all have the same timestamp, so pagination also needs the unique ID.
    with env.db.tx() as c:
        c.execute("UPDATE notifications SET created_at = (SELECT MAX(created_at) FROM notifications)")
    login(env.client, reader_email)
    path = "/portal/account/notifications"
    first = env.client.get(path).json()
    assert len(first["items"]) == 50 and first["unread"] == 51
    assert env.client.post(path + "/read", json={"ids": [i["id"] for i in first["items"]]},
                           headers=CSRF).json() == {"unread": 1}
    # A newly arriving notification cannot displace a result on page two.
    login(env.client, admin_email)
    latest = send(env).json()["id"]
    login(env.client, reader_email)
    older = env.client.get(path, params={"before": first["next_cursor"]}).json()
    assert [(i["id"], i["read"]) for i in older["items"]] == [(created[0], False)]
    assert "next_cursor" not in older
    assert env.client.post(path + "/read", json={"all": True}, headers=CSRF).json() == {"unread": 0}
    assert env.client.get(path).json()["items"][0]["id"] == latest
    assert env.client.get(path, params={"before": "invalid"}).status_code == 422
