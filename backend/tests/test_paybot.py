"""Payment bot (paybot.py): linking, sign-up without bonus, amount, anonymous relay, outcome to the person."""
import json

import httpx
import pytest
from fastapi import FastAPI, Request

from app import paybot, topup_telegram

from .conftest import CSRF, SOM, add_user

TOKEN = "777:FAKE-PAY-BOT"       # fake; real tokens are never written into tests
OWNER = 900001                   # the owner's Telegram user_id == the private chat id
PERSON = 700001
OTHER = 700002
SECRET = "test-webhook-secret"
HOOK = topup_telegram.WEBHOOK_PATH


@pytest.fixture
def tg(env):
    """Fake Bot API: every call is recorded in `calls`; sent / copied messages get increasing ids."""
    state = {"calls": [], "next_id": 500}
    fake = FastAPI()

    @fake.post("/bot{token}/{method}")
    async def method(token: str, method: str, request: Request):
        body = await request.json()
        state["calls"].append((token, method, body))
        if str(body.get("chat_id")) in state.get("blocked", set()):
            return {"ok": False, "description": "Forbidden: bot was blocked by the user"}
        if method in ("sendMessage", "copyMessage"):
            state["next_id"] += 1
            return {"ok": True, "result": {"message_id": state["next_id"]}}
        if method == "getMe":
            return {"ok": True, "result": {"username": "sf_testbot"}}
        return {"ok": True, "result": True}

    env.app.state.notify_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake),
                                                  base_url=topup_telegram.TELEGRAM_API)
    for k, v in {"telegram_login_token": TOKEN, "telegram_login_bot": "sf_testbot",
                 "alert_telegram_chat_id": str(OWNER), "topup_tg_enabled": "1", "topup_tg_webhook_secret": SECRET,
                 "site_base_url": "https://gateway.example", "registration_open": "1"}.items():
        env.db.set_setting(k, v)
    state["of"] = lambda m: [b for _, name, b in state["calls"] if name == m]
    state["to"] = lambda chat: [(name, b) for _, name, b in state["calls"] if str(b.get("chat_id")) == str(chat)]
    return state


_mid = iter(range(10_000, 99_999))


def post(env, update):
    r = env.client.post(HOOK, json={"update_id": 1, **update}, headers={"X-Telegram-Bot-Api-Secret-Token": SECRET})
    assert r.status_code == 200, r.text
    return r


def say(env, text=None, *, who=PERSON, lang="uz", photo=False, reply_to=None, chat=None):
    msg = {"message_id": next(_mid), "from": {"id": who, "first_name": "Ali", "language_code": lang},
           "chat": {"id": chat or who, "type": "private"}}
    if text is not None:
        msg["text"] = text
    if photo:
        msg["photo"] = [{"file_id": "AgAD", "width": 90, "height": 90}]
    if reply_to is not None:
        msg["reply_to_message"] = {"message_id": reply_to}
    post(env, {"message": msg})
    return msg["message_id"]


def press(env, data, *, who=PERSON, chat=None, message_id=777):
    post(env, {"callback_query": {"id": "cq", "from": {"id": who, "first_name": "Ali", "language_code": "uz"},
                                  "message": {"message_id": message_id, "chat": {"id": chat or who}}, "data": data}})


def linked_user(env, email="u@test.uz", tg_id=PERSON):
    uid = add_user(env, email)
    with env.db.tx() as c:
        c.execute("UPDATE users SET telegram_id=? WHERE id=?", (str(tg_id), uid))
    return uid


def texts_to(tg, chat):
    return [b.get("text", "") for name, b in tg["to"](chat) if name == "sendMessage"]


def requests_of(env, uid):
    return env.db.all("SELECT * FROM topup_requests WHERE user_id=? ORDER BY id", (uid,))


def open_request(env, tg, som=100_000):
    say(env, "💳 Hisobni to'ldirish")
    press(env, f"paybot:amt:{som}")


def card_id(env, uid):
    return env.db.scalar("SELECT tg_message_id FROM topup_requests WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,))


def login(env, email):
    env.client.cookies.clear()
    r = env.client.post("/portal/auth/login", json={"email": email, "password": "parol-12345"}, headers=CSRF)
    assert r.status_code == 200, r.text


# --- recognising the person ------------------------------------------------------------------------------------------
def test_telegram_account_is_recognised_and_gets_the_menu(env, tg):
    linked_user(env)
    say(env, "/start")
    (welcome,) = [b for name, b in tg["to"](PERSON) if name == "sendMessage"]
    assert "Assalomu alaykum" in welcome["text"]
    buttons = [x["text"] for row in welcome["reply_markup"]["keyboard"] for x in row]
    assert buttons == ["💳 Hisobni to'ldirish", "💰 Balans"]


def test_language_follows_telegram(env, tg):
    linked_user(env)
    say(env, "/start", lang="ru")
    assert "Здравствуйте" in texts_to(tg, PERSON)[0]


def test_stranger_is_offered_sign_up_without_a_card_number(env, tg):
    env.db.set_setting("payment_info", "8600 1234 5678 9012")
    say(env, "/start")
    (msg,) = [b for name, b in tg["to"](PERSON) if name == "sendMessage"]
    assert "ulanmagan" in msg["text"] and "https://gateway.example/terms" in msg["text"]
    assert msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "paybot:register"
    assert all("8600" not in json.dumps(b) for _, b in tg["to"](PERSON))


# --- sign-up in the bot -----------------------------------------------------------------------------------------------
def test_sign_up_in_bot_gives_no_bonus_and_records_terms(env, tg):
    env.db.set_setting("signup_bonus_micro", str(10_000 * SOM))
    say(env, "/start")
    press(env, "paybot:register")
    row = env.db.one("SELECT * FROM users WHERE telegram_id=?", (str(PERSON),))
    assert row is not None and row["status"] == "active" and row["terms_version"]
    assert env.db.scalar("SELECT balance FROM wallets WHERE user_id=?", (row["id"],)) == 0
    assert env.db.scalar("SELECT COUNT(*) FROM ledger WHERE user_id=?", (row["id"],)) == 0
    assert any("Akkaunt ochildi" in t for t in texts_to(tg, PERSON))
    press(env, "paybot:register")   # a second press does not open a second account
    assert env.db.scalar("SELECT COUNT(*) FROM users WHERE telegram_id=?", (str(PERSON),)) == 1


def test_sign_up_button_runs_to_the_end(env, tg, caplog):
    """The register button once read a name only /start has (NameError after the account was made)."""
    say(env, "/start")
    with caplog.at_level("WARNING", logger="topup_telegram"):
        press(env, "paybot:register")
    # Only the bot's own log: the USD rate task of the app may warn on a machine without network
    assert not [r for r in caplog.records if r.name == "topup_telegram" and "failed" in r.getMessage()]
    assert "Assalomu alaykum" in texts_to(tg, PERSON)[-1]


def test_sign_up_respects_closed_registration(env, tg):
    env.db.set_setting("registration_open", "0")
    press(env, "paybot:register")
    assert env.db.scalar("SELECT COUNT(*) FROM users WHERE telegram_id=?", (str(PERSON),)) == 0
    assert any("yopiq" in t for t in texts_to(tg, PERSON))


def test_bot_buttons_work_only_in_the_persons_own_chat(env, tg):
    press(env, "paybot:register", chat=-100500)
    assert env.db.scalar("SELECT COUNT(*) FROM users") == 0


# --- linking a Google / password account ------------------------------------------------------------------------------
def bot_link(env, email="u@test.uz"):
    login(env, email)
    r = env.client.post("/portal/topups/bot-link", json={}, headers=CSRF)
    env.client.cookies.clear()
    return r


def test_one_time_link_ties_telegram_to_the_account(env, tg):
    uid = add_user(env, "u@test.uz")
    r = bot_link(env)
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("https://t.me/sf_testbot?start=")
    token = url.split("start=")[1]
    assert paybot.START_RE.match(token)
    assert env.db.scalar("SELECT COUNT(*) FROM paybot_links WHERE token_hash=?", (token,)) == 0   # only the hash
    say(env, f"/start {token}")
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,), default=None) is None   # asks first
    press(env, "paybot:link_yes")
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,)) == str(PERSON)
    sent = texts_to(tg, PERSON)
    assert any("u@test.uz" in t and "ulandi" in t for t in sent)
    assert any("Qancha to'ldirmoqchisiz" in t for t in sent)           # straight to the amount
    say(env, f"/start {token}", who=OTHER)                              # single use
    assert any("eskirgan" in t for t in texts_to(tg, OTHER))
    assert env.db.scalar("SELECT COUNT(*) FROM users WHERE telegram_id=?", (str(OTHER),)) == 0
    assert bot_link(env).json()["url"] == "https://t.me/sf_testbot?start=pay"   # already linked: no token


def test_link_asks_before_binding_and_shows_only_a_masked_email(env, tg):
    """Security audit 2026-12-09: a link someone else sent must not bind this Telegram without a "Yes"."""
    uid = add_user(env, "attacker@test.uz")
    token = bot_link(env, "attacker@test.uz").json()["url"].split("start=")[1]
    say(env, f"/start {token}")
    (ask,) = [b for name, b in tg["to"](PERSON) if name == "sendMessage"]
    assert "a***r@test.uz" in ask["text"] and "attacker@test.uz" not in ask["text"]
    buttons = [b["callback_data"] for b in ask["reply_markup"]["inline_keyboard"][0]]
    assert buttons == ["paybot:link_yes", "paybot:link_no"]
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,), default=None) is None
    press(env, "paybot:link_no")
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,), default=None) is None
    assert any("Ulanmadi" in t for t in texts_to(tg, PERSON))
    press(env, "paybot:link_yes")                     # a late "Yes" after "No" binds nothing
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,), default=None) is None


def test_link_yes_counts_once_and_only_in_the_persons_chat(env, tg):
    uid = add_user(env, "u@test.uz")
    token = bot_link(env).json()["url"].split("start=")[1]
    say(env, f"/start {token}")
    press(env, "paybot:link_yes", chat=-100500)       # not the person's own chat
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,), default=None) is None
    press(env, "paybot:link_yes", who=OTHER)          # someone else's chat has nothing waiting
    assert env.db.scalar("SELECT COUNT(*) FROM users WHERE telegram_id=?", (str(OTHER),)) == 0
    press(env, "paybot:link_yes")
    press(env, "paybot:link_yes")
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,)) == str(PERSON)
    assert sum("ulandi" in t for t in texts_to(tg, PERSON)) == 1


def test_link_expired_while_waiting_for_yes(env, tg):
    uid = add_user(env, "u@test.uz")
    token = bot_link(env).json()["url"].split("start=")[1]
    say(env, f"/start {token}")
    with env.db.tx() as c:
        c.execute("UPDATE paybot_links SET expires_at=1")
    press(env, "paybot:link_yes")
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,), default=None) is None
    assert any("eskirgan" in t for t in texts_to(tg, PERSON))


def test_expired_link_is_refused(env, tg):
    uid = add_user(env, "u@test.uz")
    token = bot_link(env).json()["url"].split("start=")[1]
    with env.db.tx() as c:
        c.execute("UPDATE paybot_links SET expires_at=1")
    say(env, f"/start {token}")
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,), default=None) is None


def test_link_never_moves_a_telegram_from_another_account(env, tg):
    linked_user(env, "first@test.uz")
    uid = add_user(env, "u@test.uz")
    token = bot_link(env).json()["url"].split("start=")[1]
    say(env, f"/start {token}")
    assert env.db.scalar("SELECT telegram_id FROM users WHERE id=?", (uid,), default=None) is None
    assert any("boshqa akkauntga ulangan" in t for t in texts_to(tg, PERSON))


def test_link_is_rate_limited(env, tg):
    add_user(env, "u@test.uz")
    codes = [bot_link(env).status_code for _ in range(paybot.LINKS_PER_HOUR + 1)]
    assert codes[:-1] == [200] * paybot.LINKS_PER_HOUR and codes[-1] == 429


def test_bot_link_needs_the_bot_enabled(env, tg):
    add_user(env, "u@test.uz")
    env.db.set_setting("topup_tg_enabled", "0")
    assert bot_link(env).status_code == 400


def test_summary_shows_the_bot_not_the_card(env, tg):
    env.db.set_setting("payment_info", "8600 1234 5678 9012 @owner_handle")
    add_user(env, "u@test.uz")
    login(env, "u@test.uz")
    r = env.client.get("/portal/account/summary")
    assert r.status_code == 200
    assert "8600" not in r.text and "owner_handle" not in r.text and "payment_info" not in r.json()
    assert r.json()["paybot"] == {"enabled": True, "linked": False}


# --- the amount and the request ---------------------------------------------------------------------------------------
def test_preset_creates_one_request_and_notifies_owner(env, tg):
    uid = linked_user(env)
    open_request(env, tg, 100_000)
    press(env, "paybot:amt:100000")                       # double press
    (req,) = requests_of(env, uid)
    assert req["amount"] == 100_000 * SOM and req["note"] == "Telegram bot" and req["status"] == "pending"
    cards = [b for b in tg["of"]("sendMessage") if str(b["chat_id"]) == str(OWNER) and b.get("reply_markup")]
    assert len(cards) == 1 and cards[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"topup:approve:{req['id']}"
    assert any("#%d" % req["id"] in t for t in texts_to(tg, PERSON))


def test_typed_amount_is_parsed_and_minimum_enforced(env, tg):
    uid = linked_user(env)
    say(env, "💳 Hisobni to'ldirish")
    say(env, "yuz ming")
    assert any("raqam bilan" in t for t in texts_to(tg, PERSON))
    say(env, "5 000")
    assert requests_of(env, uid) == [] and any("Eng kam" in t for t in texts_to(tg, PERSON))
    say(env, "150 000 so'm")
    (req,) = requests_of(env, uid)
    assert req["amount"] == 150_000 * SOM


def test_open_request_is_not_duplicated(env, tg):
    uid = linked_user(env)
    open_request(env, tg)
    say(env, "💳 Hisobni to'ldirish")
    assert len(requests_of(env, uid)) == 1
    assert any("ochiq so'rov bor" in t for t in texts_to(tg, PERSON))


def test_balance_button(env, tg):
    linked_user(env)
    say(env, "💰 Balans")
    assert texts_to(tg, PERSON)[-1] == "Balans: 0.00 so'm"


# --- anonymous relay --------------------------------------------------------------------------------------------------
def test_receipt_reaches_owner_and_reply_comes_back_without_owner_identity(env, tg):
    uid = linked_user(env)
    open_request(env, tg)
    card = card_id(env, uid)
    receipt = say(env, photo=True)
    (copy,) = [b for b in tg["of"]("copyMessage") if str(b["chat_id"]) == str(OWNER)]
    assert copy["from_chat_id"] == str(PERSON) and copy["message_id"] == receipt
    assert copy["reply_parameters"]["message_id"] == card
    copied_id = tg["next_id"]

    answer = say(env, "Karta: 8600 0000 0000 0000", who=OWNER, reply_to=copied_id)
    (back,) = [b for b in tg["of"]("copyMessage") if str(b["chat_id"]) == str(PERSON)]
    assert back["from_chat_id"] == str(OWNER) and back["message_id"] == answer
    # Nothing the person receives names the owner: copies carry no sender, texts never mention the owner.
    for name, body in tg["to"](PERSON):
        if name == "sendMessage":
            assert str(OWNER) not in body["text"]
    assert tg["of"]("setMessageReaction")[0]["message_id"] == answer


def test_owner_can_answer_on_the_request_card_and_send_the_card_template(env, tg):
    uid = linked_user(env)
    env.db.set_setting("payment_info", "8600 1111 2222 3333\nISM FAMILIYA")
    open_request(env, tg)
    say(env, "/karta", who=OWNER, reply_to=card_id(env, uid))
    assert any("8600 1111 2222 3333" in t for t in texts_to(tg, PERSON))


def test_card_template_missing_is_reported_to_owner(env, tg):
    uid = linked_user(env)
    open_request(env, tg)
    say(env, "/karta", who=OWNER, reply_to=card_id(env, uid))
    assert any("payment_info" in t for t in texts_to(tg, OWNER))


def test_owner_reply_to_unrelated_message_goes_nowhere(env, tg):
    linked_user(env)
    say(env, "salom", who=OWNER, reply_to=123456)
    assert tg["of"]("copyMessage") == []
    assert any("bog'lanmagan" in t for t in texts_to(tg, OWNER))


def test_owner_plain_message_gets_help(env, tg):
    say(env, "salom", who=OWNER)
    assert any("Reply" in t for t in texts_to(tg, OWNER)) and tg["of"]("copyMessage") == []


def test_someone_else_replying_is_not_treated_as_owner(env, tg):
    uid = linked_user(env)
    linked_user(env, "other@test.uz", OTHER)
    open_request(env, tg)
    say(env, "menga ham", who=OTHER, reply_to=card_id(env, uid))
    assert [b for b in tg["of"]("copyMessage") if str(b["chat_id"]) == str(PERSON)] == []


def test_question_without_request_goes_under_one_header(env, tg):
    uid = linked_user(env)
    say(env, "API kalit qanday olinadi?")
    say(env, "yana bir savol")
    heads = [b for b in tg["of"]("sendMessage") if str(b["chat_id"]) == str(OWNER)]
    assert len(heads) == 1 and "so'rovsiz" in heads[0]["text"] and f"id {uid}" in heads[0]["text"]
    copies = [b for b in tg["of"]("copyMessage") if str(b["chat_id"]) == str(OWNER)]
    assert len(copies) == 2 and copies[0]["reply_parameters"] == copies[1]["reply_parameters"]
    # the owner can answer on the header as well
    say(env, "Kalitlar bo'limida", who=OWNER, reply_to=copies[0]["reply_parameters"]["message_id"])
    assert len([b for b in tg["of"]("copyMessage") if str(b["chat_id"]) == str(PERSON)]) == 1


def test_unsupported_content_and_spam_limit(env, tg):
    linked_user(env)
    post(env, {"message": {"message_id": 1, "from": {"id": PERSON}, "chat": {"id": PERSON, "type": "private"},
                           "sticker": {"file_id": "x"}}})
    assert any("Faqat matn" in t for t in texts_to(tg, PERSON))
    for i in range(paybot.USER_PER_MINUTE + 2):
        say(env, f"xabar {i}")
    copies = [b for b in tg["of"]("copyMessage") if str(b["chat_id"]) == str(OWNER)]
    assert len(copies) == paybot.USER_PER_MINUTE
    assert any("Juda ko'p" in t for t in texts_to(tg, PERSON))


def test_blocked_delivery_is_reported_to_owner(env, tg):
    uid = linked_user(env)
    open_request(env, tg)
    tg["blocked"] = {str(PERSON)}
    say(env, "javob", who=OWNER, reply_to=card_id(env, uid))
    assert any("Yetkazilmadi" in t for t in texts_to(tg, OWNER))


# --- the outcome -------------------------------------------------------------------------------------------------------
def owner_press(env, tid, action="approve"):
    msg_id = env.db.scalar("SELECT tg_message_id FROM topup_requests WHERE id=?", (tid,))
    post(env, {"callback_query": {"id": "cq1", "from": {"id": OWNER, "first_name": "Ega"},
                                  "message": {"message_id": msg_id, "chat": {"id": OWNER}},
                                  "data": f"topup:{action}:{tid}"}})


def test_approval_in_telegram_credits_and_tells_the_person_once(env, tg):
    uid = linked_user(env)
    open_request(env, tg, 250_000)
    (req,) = requests_of(env, uid)
    owner_press(env, req["id"])
    owner_press(env, req["id"])
    assert env.db.scalar("SELECT balance FROM wallets WHERE user_id=?", (uid,)) == 250_000 * SOM
    told = [t for t in texts_to(tg, PERSON) if "tasdiqlandi" in t]
    assert told == [f"✅ So'rov #{req['id']} tasdiqlandi: +250 000 so'm.\nBalans: 250 000 so'm"]


def test_panel_rejection_tells_the_person_with_the_note(env, tg):
    uid = linked_user(env)
    add_user(env, "admin@test.uz", role="admin")
    open_request(env, tg)
    (req,) = requests_of(env, uid)
    login(env, "admin@test.uz")
    r = env.client.post(f"/portal/admin/topups/{req['id']}/resolve",
                        json={"action": "reject", "admin_note": "To'lov topilmadi"}, headers=CSRF)
    assert r.status_code == 200, r.text
    told = [t for t in texts_to(tg, PERSON) if "rad etildi" in t]
    assert told == [f"❌ So'rov #{req['id']} rad etildi.\nIzoh: To'lov topilmadi"]


def test_person_without_telegram_is_not_messaged(env, tg):
    uid = add_user(env, "u@test.uz")
    login(env, "u@test.uz")
    tid = env.client.post("/portal/topups", json={"amount": 50_000 * SOM}, headers=CSRF).json()["item"]["id"]
    env.client.cookies.clear()
    owner_press(env, tid)
    assert env.db.scalar("SELECT status FROM topup_requests WHERE id=?", (tid,)) == "approved"
    assert env.db.scalar("SELECT tg_user_notified_at FROM topup_requests WHERE id=?", (tid,), default=None) is None
    assert uid


def test_disabled_bot_stays_silent(env, tg):
    linked_user(env)
    env.db.set_setting("topup_tg_enabled", "0")
    say(env, "/start")
    assert tg["calls"] == []
