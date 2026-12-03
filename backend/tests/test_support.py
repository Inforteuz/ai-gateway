import asyncio

from app import monitor, support

from .conftest import CSRF, add_user


def login(client, email, password="parol-12345"):
    r = client.post("/portal/auth/login", json={"email": email, "password": password}, headers=CSRF)
    assert r.status_code == 200, r.text


def setup(env):
    admin = add_user(env, "boss@test.uz", role="admin")
    alice = add_user(env, "alice@test.uz", balance_som=5000)
    bob = add_user(env, "bob@test.uz")
    return admin, alice, bob


def say(client, text, uid=None):
    path = f"/portal/admin/support/{uid}" if uid else "/portal/account/support"
    return client.post(path, json={"body": text}, headers=CSRF)


def test_user_and_admin_talk_with_unread_counts(env, monkeypatch):
    sent = []

    async def fake_tg(app, text):
        sent.append(text)
        return True, ""

    monkeypatch.setattr(monitor, "send_telegram", fake_tg)
    _, alice, _ = setup(env)

    login(env.client, "alice@test.uz")
    assert env.client.get("/portal/account/support").json() == {"messages": [], "has_more": False, "unread": 0,
                                                                "seen_upto": 0}
    r = say(env.client, "  Salom, kalit ishlamayapti  ")
    assert r.status_code == 200, r.text
    first = r.json()["message"]
    assert first["from"] == "user" and first["body"] == "Salom, kalit ishlamayapti"
    say(env.client, "Yana bir savol")
    # one Telegram alert per conversation while the owner is being written to in a burst
    assert len(sent) == 1 and "alice@test.uz" in sent[0] and "Salom, kalit ishlamayapti" in sent[0]

    login(env.client, "boss@test.uz")
    inbox = env.client.get("/portal/admin/support").json()
    assert inbox["unread"] == 2 and inbox["threads"] == 1
    item = inbox["items"][0]
    assert item["user"] == {"id": alice, "name": "alice", "email": "alice@test.uz"}
    assert item["unread"] == 2 and item["last_text"] == "Yana bir savol" and item["last_from"] == "user"
    alert = env.client.get("/portal/admin/support/unread").json()
    assert alert["unread"] == 2 and alert["threads"] == 1
    assert alert["last"]["user_id"] == alice and alert["last"]["body"] == "Yana bir savol"
    assert alert["last"]["name"] == "alice"

    chat = env.client.get(f"/portal/admin/support/{alice}").json()
    assert [m["body"] for m in chat["messages"]] == ["Salom, kalit ishlamayapti", "Yana bir savol"]
    assert chat["user"]["email"] == "alice@test.uz" and chat["user"]["balance"] == 5000 * 10**6
    assert chat["unread"] == 0  # opening the conversation reads it
    assert chat["seen_upto"] == chat["messages"][-1]["id"]  # the user has seen their own messages

    reply = say(env.client, "Kalitni qayta yarating", uid=alice)
    assert reply.status_code == 200, reply.text
    rid = reply.json()["message"]["id"]
    assert env.client.get(f"/portal/admin/support/{alice}?after={rid - 1}").json()["messages"][0]["from"] == "admin"

    assert env.client.get("/portal/admin/support/unread").json()["last"] is None

    login(env.client, "alice@test.uz")
    alert = env.client.get("/portal/account/support/unread").json()
    assert alert == {"unread": 1, "last": {"id": rid, "body": "Kalitni qayta yarating"}}
    new = env.client.get(f"/portal/account/support?after={first['id']}").json()
    assert [m["body"] for m in new["messages"]] == ["Yana bir savol", "Kalitni qayta yarating"]
    # polling with `after` does not need the history; it still reads what it returned
    assert env.client.get("/portal/account/support/unread").json() == {"unread": 0, "last": None}
    # the user's messages show as read by the administrator
    assert new["seen_upto"] >= new["messages"][0]["id"]
    # who answered is not shown to the user
    assert set(new["messages"][-1]) == {"id", "from", "body", "created_at"}


def test_user_sees_only_their_own_conversation(env):
    _, alice, bob = setup(env)
    login(env.client, "alice@test.uz")
    say(env.client, "Alice yozdi")

    login(env.client, "bob@test.uz")
    assert env.client.get("/portal/account/support").json()["messages"] == []
    assert env.client.post(f"/portal/admin/support/{alice}", json={"body": "x"}, headers=CSRF).status_code == 403
    for path in ("/portal/admin/support", "/portal/admin/support/unread", f"/portal/admin/support/{alice}"):
        assert env.client.get(path).status_code == 403, path
    # a user's own message never lands in another account
    say(env.client, "Bob yozdi")
    assert [m["body"] for m in env.client.get("/portal/account/support").json()["messages"]] == ["Bob yozdi"]

    env.client.post("/portal/auth/logout", headers=CSRF)
    env.client.cookies.clear()
    assert env.client.get("/portal/account/support").status_code == 401
    assert say(env.client, "anon").status_code == 401


def test_posts_need_the_csrf_header(env):
    setup(env)
    login(env.client, "alice@test.uz")
    r = env.client.post("/portal/account/support", json={"body": "salom"})
    assert r.status_code == 403
    assert env.db.scalar("SELECT COUNT(*) FROM support_messages") == 0


def test_message_size_and_empty(env):
    setup(env)
    login(env.client, "alice@test.uz")
    assert say(env.client, "   \n ").json()["error"]["code"] == "message_empty"
    assert say(env.client, "x" * (support.BODY_MAX + 1)).json()["error"]["code"] == "message_too_long"
    assert say(env.client, "y" * support.BODY_MAX).status_code == 200
    # far larger bodies are refused by validation before anything is stored
    assert say(env.client, "z" * (support.BODY_MAX * 2 + 1)).status_code in (400, 422)
    assert env.db.scalar("SELECT COUNT(*) FROM support_messages") == 1


def test_user_rate_limits(env):
    _, alice, _ = setup(env)
    login(env.client, "alice@test.uz")
    for i in range(support.USER_PER_MINUTE):
        assert say(env.client, f"m{i}").status_code == 200
    r = say(env.client, "one too many")
    assert r.status_code == 429 and r.json()["error"]["code"] == "support_rate_limited"
    assert r.headers["Retry-After"] == "60"

    # a minute later the per-minute limit is free again, the hourly one still counts
    with env.db.tx() as c:
        c.execute("UPDATE support_messages SET created_at = created_at - 120")
        for i in range(support.USER_PER_HOUR - support.USER_PER_MINUTE * 2):
            c.execute("INSERT INTO support_messages(user_id, sender, body, created_at) VALUES (?,?,?,?)",
                      (alice, "user", "old", support.now() - 1800))
    for i in range(support.USER_PER_MINUTE):
        assert say(env.client, f"n{i}").status_code == 200
    with env.db.tx() as c:
        c.execute("UPDATE support_messages SET created_at = created_at - 120")
    assert say(env.client, "hour").status_code == 429

    # the administrator is not limited
    login(env.client, "boss@test.uz")
    for i in range(support.USER_PER_MINUTE + 2):
        assert say(env.client, f"a{i}", uid=alice).status_code == 200


def test_ip_limit_spans_accounts(env, monkeypatch):
    setup(env)
    monkeypatch.setattr(support, "IP_PER_MINUTE", 3)
    login(env.client, "alice@test.uz")
    for i in range(2):
        assert say(env.client, f"a{i}").status_code == 200
    login(env.client, "bob@test.uz")
    assert say(env.client, "b0").status_code == 200
    assert say(env.client, "b1").status_code == 429


def test_admin_can_write_first_and_unknown_user_is_404(env):
    _, alice, _ = setup(env)
    login(env.client, "boss@test.uz")
    assert say(env.client, "salom", uid=999999).status_code == 404
    assert env.client.get("/portal/admin/support/999999").status_code == 404
    assert say(env.client, "Hisobingizga bonus tushdi", uid=alice).status_code == 200
    login(env.client, "alice@test.uz")
    assert env.client.get("/portal/account/support/unread").json()["unread"] == 1
    assert env.client.get("/portal/account/support").json()["unread"] == 0


def test_inbox_newest_first_search_and_history_pages(env, monkeypatch):
    monkeypatch.setattr(support, "PAGE", 3)
    _, alice, bob = setup(env)
    login(env.client, "alice@test.uz")
    for i in range(5):
        say(env.client, f"a{i}")
    with env.db.tx() as c:
        c.execute("UPDATE support_threads SET last_at = last_at - 100")
    login(env.client, "bob@test.uz")
    say(env.client, "b0")

    login(env.client, "boss@test.uz")
    items = env.client.get("/portal/admin/support").json()["items"]
    assert [i["user"]["email"] for i in items] == ["bob@test.uz", "alice@test.uz"]
    assert [i["user"]["email"] for i in env.client.get("/portal/admin/support?q=ALI").json()["items"]] == ["alice@test.uz"]
    assert env.client.get("/portal/admin/support?q=%25").json()["items"] == []

    page = env.client.get(f"/portal/admin/support/{alice}").json()
    assert [m["body"] for m in page["messages"]] == ["a2", "a3", "a4"] and page["has_more"] is True
    older = env.client.get(f"/portal/admin/support/{alice}?before={page['messages'][0]['id']}").json()
    assert [m["body"] for m in older["messages"]] == ["a0", "a1"] and older["has_more"] is False


def test_telegram_failure_does_not_break_sending(env, monkeypatch):
    async def broken(app, text):
        raise RuntimeError("boom")

    monkeypatch.setattr(monitor, "send_telegram", broken)
    setup(env)
    login(env.client, "alice@test.uz")
    assert say(env.client, "salom").status_code == 200
    assert env.db.scalar("SELECT COUNT(*) FROM support_messages") == 1


def test_telegram_quiet_window_reopens(env, monkeypatch):
    sent = []

    async def fake_tg(app, text):
        sent.append(text)
        return True, ""

    monkeypatch.setattr(monitor, "send_telegram", fake_tg)
    _, alice, _ = setup(env)
    login(env.client, "alice@test.uz")
    mid = say(env.client, "birinchi").json()["message"]["id"]
    with env.db.tx() as c:
        c.execute("UPDATE support_threads SET tg_notified_at = tg_notified_at - ?", (support.TG_QUIET + 1,))
    say(env.client, "q" * 1000)
    assert len(sent) == 2 and sent[1].count("q") == support.TG_PREVIEW and "…" in sent[1]
    # a direct call for an already announced conversation stays quiet
    asyncio.run(support.notify_owner(env.client.app, alice, mid))
    assert len(sent) == 2


def _telegram_user(env, uid, tg="777000111"):
    with env.db.tx() as c:
        c.execute("UPDATE users SET telegram_id=? WHERE id=?", (tg, uid))
    env.db.set_setting("telegram_login_token", "test-login-bot")


def test_reply_reaches_a_telegram_user_through_the_login_bot(env, monkeypatch):
    sent = []

    async def fake_send(app, token, chat_id, text):
        sent.append((token, chat_id, text))
        return True

    monkeypatch.setattr(support, "bot_send", fake_send)
    _, alice, bob = setup(env)
    _telegram_user(env, alice)
    login(env.client, "boss@test.uz")
    assert say(env.client, "Kalitni qayta yarating", uid=alice).status_code == 200
    assert len(sent) == 1
    token, chat, text = sent[0]
    assert token == "test-login-bot" and chat == "777000111"
    assert "Kalitni qayta yarating" in text and text.endswith("/app/support")

    # a burst of replies sends one Telegram message
    say(env.client, "Yana bir narsa", uid=alice)
    assert len(sent) == 1
    with env.db.tx() as c:
        c.execute("UPDATE support_threads SET tg_user_notified_at = tg_user_notified_at - ?",
                  (support.USER_TG_QUIET + 1,))
    say(env.client, "Uchinchi", uid=alice)
    assert len(sent) == 2

    # an account without Telegram gets nothing
    assert say(env.client, "Salom", uid=bob).status_code == 200
    assert len(sent) == 2


def test_no_bot_or_a_refusing_telegram_does_not_break_the_reply(env, monkeypatch):
    calls = []

    async def refused(app, token, chat_id, text):
        calls.append(chat_id)
        return False

    monkeypatch.setattr(support, "bot_send", refused)
    _, alice, _ = setup(env)
    with env.db.tx() as c:
        c.execute("UPDATE users SET telegram_id='555' WHERE id=?", (alice,))
    login(env.client, "boss@test.uz")
    # no bot token configured: nothing is attempted
    env.db.set_setting("telegram_login_token", "")
    env.db.set_setting("alert_telegram_token", "")
    assert say(env.client, "bir", uid=alice).status_code == 200
    assert calls == []
    # the owner's alert bot never writes to users
    env.db.set_setting("alert_telegram_token", "owner-alert-bot")
    with env.db.tx() as c:
        c.execute("UPDATE support_threads SET tg_user_notified_at = 0")
    assert say(env.client, "bir yarim", uid=alice).status_code == 200
    assert calls == []
    # the bot refuses (the user never allowed it to write): the reply is still saved
    env.db.set_setting("telegram_login_token", "test-login-bot")
    assert say(env.client, "ikki", uid=alice).status_code == 200
    assert calls == ["555"]
    assert env.db.scalar("SELECT COUNT(*) FROM support_messages WHERE sender='admin'") == 3


def test_bot_send_never_logs_the_token(env, caplog):
    import httpx

    class Boom:
        async def post(self, url, json):
            raise httpx.ConnectError(f"cannot reach {url}")

    class App:
        class state:
            notify_http = Boom()

    with caplog.at_level("INFO"):
        assert asyncio.run(support.bot_send(App, "SECRET-TOKEN", "1", "x")) is False
    assert "SECRET-TOKEN" not in caplog.text
