"""Payment bot: top-ups go through the login bot's private chat instead of a card number on the site.

Flow (owner's design, 2026-12-05):
  1. A person opens the bot. A site account that signed in with Telegram (`users.telegram_id`) is
     recognised at once. Google / password accounts press "Pay via the bot" on the Billing page, which
     gives a one-time `t.me/<bot>?start=<token>` link (15 minutes, single use, only its hash is stored);
     /start <token> asks "Link this Telegram to a***@x?" and only the "Yes" button writes the Telegram id
     into the account (security audit 2026-12-09: someone could send their own link to a person whose
     Telegram is not linked yet, and that person's top-ups and Telegram sign-ins would land in the
     sender's account). A stranger may open an account right in
     the bot — WITHOUT the signup bonus: the bot sees no IP address, so the one-bonus-per-IP rule
     (`abuse.signup_bonus`) could not hold there.
  2. "Top up" -> the amount -> a `topup_requests` row (`topups.create`, the same as the site form) and
     the owner gets the usual card with Approve / Reject buttons (`topup_telegram.notify_new`).
  3. Whatever a linked person sends (text, a photo of the receipt, a file) is COPIED to the owner's chat:
     as a reply to the request card while a request is open (or for a day after it was resolved),
     otherwise under a short header naming the person (the site's support link points to this bot too). The owner
     replies to any of those messages and the bot copies the reply back. `copyMessage` carries no
     "forwarded from" header, so neither side sees the other's Telegram account; the person only ever
     talks to the bot. `/karta` as a reply sends the `payment_info` setting (owner-only template).
  4. Approve / Reject runs `topups.resolve` exactly as before; the person then gets the outcome
     (`notify_resolved`, once per request, also when resolved in the admin panel).

Updates arrive through the existing webhook (`topup_telegram.webhook`); the webhook must be connected
with `message` among the allowed updates (`topup_telegram.webhook_connect` does that).
Messages are plain text (no parse_mode). Only the type of httpx errors is logged, never the token.
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
import time
from collections import defaultdict, deque

from fastapi.concurrency import run_in_threadpool

from . import oauth, topups
from .billing import MICRO
from .common import TERMS_VERSION, ApiError
from .db import Database, now
from .monitor import fmt_som
from .topup_telegram import admin_ids, bot_token, call, chat_id, enabled

log = logging.getLogger("paybot")

LINK_TTL = 15 * 60
LINKS_PER_HOUR = 10
START_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
CALLBACK_RE = re.compile(r"^paybot:(register|topup|link_yes|link_no|amt:\d{1,9})$")
LINK_STATE = "link:"         # paybot_state.state while a link waits for "Yes": link:<sha256 of the token>
PRESETS = (50_000, 100_000, 250_000, 500_000)   # so'm, the same as the old site form
MAX_AMOUNT_SOM = 100_000_000
FOLLOW_UP = 24 * 3600        # how long after a request was resolved the chat about it stays open
USER_PER_MINUTE = 10
USER_PER_HOUR = 60
RELAY_KEEP = 90 * 24 * 3600
HEAD_REUSE = 30 * 60         # messages without a request card hang on one header per half hour


# --- texts ---------------------------------------------------------------------------------------------------------
T: dict[str, dict[str, str]] = {
    "btn_topup": {"uz": "💳 Hisobni to'ldirish", "ru": "💳 Пополнить баланс", "en": "💳 Top up"},
    "btn_balance": {"uz": "💰 Balans", "ru": "💰 Баланс", "en": "💰 Balance"},
    "btn_register": {"uz": "📝 Ro'yxatdan o'tish", "ru": "📝 Зарегистрироваться", "en": "📝 Sign up"},
    "welcome": {
        "uz": "Assalomu alaykum, {name}! Bu bot orqali {site} hisobingizni to'ldirasiz.\n\n"
              "«💳 Hisobni to'ldirish» tugmasini bosing — administrator to'lov ma'lumotini shu yerga yuboradi. "
              "Savollaringizni ham shu yerga yozishingiz mumkin.",
        "ru": "Здравствуйте, {name}! Через этого бота вы пополняете баланс на {site}.\n\n"
              "Нажмите «💳 Пополнить баланс» — администратор пришлёт реквизиты сюда. Вопросы тоже можно писать сюда.",
        "en": "Hello, {name}! This bot tops up your {site} balance.\n\n"
              "Press “💳 Top up” and the administrator will send the payment details here. You can ask questions here too."},
    "unknown": {
        "uz": "Bu Telegram hisobi {site} akkauntiga ulanmagan.\n\n"
              "• Saytda akkauntingiz bo'lsa: saytga kiring, «Hisob» bo'limida «Bot orqali to'lash» tugmasini bosing.\n"
              "• Akkauntingiz yo'q bo'lsa: pastdagi tugma bilan shu yerda ro'yxatdan o'ting.\n\n"
              "Ro'yxatdan o'tish orqali foydalanish shartlariga rozilik bildirasiz: {site}/terms",
        "ru": "Этот Telegram не привязан к аккаунту {site}.\n\n"
              "• Есть аккаунт на сайте: войдите на сайт и в разделе «Баланс» нажмите «Оплатить через бота».\n"
              "• Аккаунта нет: зарегистрируйтесь здесь кнопкой ниже.\n\n"
              "Регистрируясь, вы принимаете условия использования: {site}/terms",
        "en": "This Telegram account is not linked to a {site} account.\n\n"
              "• Have an account on the site: sign in, open “Balance” and press “Pay via the bot”.\n"
              "• No account yet: sign up right here with the button below.\n\n"
              "By signing up you accept the terms of use: {site}/terms"},
    "registered": {
        "uz": "✅ Akkaunt ochildi. Saytga ham shu Telegram orqali kirasiz: {site}/login",
        "ru": "✅ Аккаунт создан. На сайт входите через этот же Telegram: {site}/login",
        "en": "✅ Account created. Sign in to the site with this same Telegram: {site}/login"},
    "registration_closed": {
        "uz": "Ro'yxatdan o'tish hozircha yopiq.", "ru": "Регистрация сейчас закрыта.",
        "en": "Sign-up is closed for now."},
    "link_confirm": {
        "uz": "Bu Telegram {email} akkauntiga ulansinmi?\n\nUlangandan keyin shu Telegram orqali saytga kirasiz va "
              "to'lovlar o'sha akkauntga tushadi. Akkaunt sizniki bo'lmasa, «Yo'q»ni bosing.",
        "ru": "Привязать этот Telegram к аккаунту {email}?\n\nПосле привязки вход на сайт через этот Telegram и "
              "пополнения будут относиться к этому аккаунту. Если аккаунт не ваш, нажмите «Нет».",
        "en": "Link this Telegram to the account {email}?\n\nAfter linking, signing in to the site with this "
              "Telegram and top-ups go to that account. If the account is not yours, press “No”."},
    "btn_link_yes": {"uz": "✅ Ha, ulash", "ru": "✅ Да, привязать", "en": "✅ Yes, link"},
    "btn_link_no": {"uz": "Yo'q", "ru": "Нет", "en": "No"},
    "link_cancelled": {
        "uz": "Ulanmadi. Telegram hech qaysi akkauntga ulanmagan.",
        "ru": "Привязка отменена. Telegram не привязан ни к какому аккаунту.",
        "en": "Not linked. This Telegram is not linked to any account."},
    "linked": {
        "uz": "✅ Telegram {email} akkauntiga ulandi.", "ru": "✅ Telegram привязан к аккаунту {email}.",
        "en": "✅ Telegram is now linked to {email}."},
    "already_linked": {
        "uz": "Bu Telegram allaqachon shu akkauntga ulangan.", "ru": "Этот Telegram уже привязан к этому аккаунту.",
        "en": "This Telegram is already linked to this account."},
    "link_bad": {
        "uz": "Havola eskirgan yoki ishlatilgan. Saytdagi «Bot orqali to'lash» tugmasini qayta bosing.",
        "ru": "Ссылка устарела или уже использована. Нажмите «Оплатить через бота» на сайте ещё раз.",
        "en": "The link has expired or was already used. Press “Pay via the bot” on the site again."},
    "link_tg_taken": {
        "uz": "Bu Telegram boshqa akkauntga ulangan. Shu akkaunt bilan davom eting yoki yordam bo'limiga yozing.",
        "ru": "Этот Telegram привязан к другому аккаунту. Продолжите с ним или напишите в поддержку.",
        "en": "This Telegram is linked to another account. Continue with that one or contact support."},
    "link_account_taken": {
        "uz": "Bu akkauntga boshqa Telegram ulangan. O'sha Telegram'dan foydalaning yoki yordam bo'limiga yozing.",
        "ru": "К этому аккаунту привязан другой Telegram. Используйте его или напишите в поддержку.",
        "en": "Another Telegram is linked to this account. Use that one or contact support."},
    "inactive": {
        "uz": "Hisobingiz faol emas. Yordam bo'limiga yozing.", "ru": "Ваш аккаунт не активен. Напишите в поддержку.",
        "en": "Your account is not active. Please contact support."},
    "ask_amount": {
        "uz": "Qancha to'ldirmoqchisiz? Tugmani tanlang yoki summani so'mda yozing (eng kami {min}).",
        "ru": "На какую сумму пополнить? Выберите кнопку или напишите сумму в сумах (минимум {min}).",
        "en": "How much? Pick a button or type the amount in so'm (at least {min})."},
    "bad_amount": {
        "uz": "Summani raqam bilan yozing, masalan: 150000", "ru": "Напишите сумму цифрами, например: 150000",
        "en": "Type the amount as a number, e.g. 150000"},
    "created": {
        "uz": "📨 So'rov #{id} qabul qilindi: {amount}.\n\nAdministrator to'lov ma'lumotini shu chatga yuboradi. "
              "To'lagach, chekni (rasm yoki fayl) shu yerga yuboring. Savollaringizni ham shu yerga yozing.",
        "ru": "📨 Заявка #{id} принята: {amount}.\n\nАдминистратор пришлёт реквизиты в этот чат. "
              "После оплаты отправьте сюда чек (фото или файл). Вопросы тоже пишите сюда.",
        "en": "📨 Request #{id} received: {amount}.\n\nThe administrator will send the payment details to this chat. "
              "After paying, send the receipt (photo or file) here. Ask any questions here as well."},
    "open_request": {
        "uz": "Sizda ochiq so'rov bor: #{id}, {amount}. Chek yoki savolingizni shu yerga yuboring — administratorga yetkaziladi.",
        "ru": "У вас есть открытая заявка: #{id}, {amount}. Отправьте сюда чек или вопрос — он дойдёт до администратора.",
        "en": "You have an open request: #{id}, {amount}. Send the receipt or your question here and it reaches the administrator."},
    "help": {
        "uz": "To'ldirish uchun «💳 Hisobni to'ldirish» tugmasini bosing. Savolingiz bo'lsa, shu yerga oddiy matn bilan yozing.",
        "ru": "Чтобы пополнить, нажмите «💳 Пополнить баланс». Если есть вопрос, просто напишите его сюда.",
        "en": "Press “💳 Top up” to add funds. If you have a question, just write it here."},
    "balance": {
        "uz": "Balans: {balance}", "ru": "Баланс: {balance}", "en": "Balance: {balance}"},
    "unsupported": {
        "uz": "Faqat matn, rasm yoki fayl yuborish mumkin.", "ru": "Можно отправить только текст, фото или файл.",
        "en": "Only text, photos and files can be sent."},
    "slow_down": {
        "uz": "Juda ko'p xabar. Biroz kuting.", "ru": "Слишком много сообщений. Подождите немного.",
        "en": "Too many messages. Please wait a little."},
    "not_delivered": {
        "uz": "Xabar yetkazilmadi, birozdan keyin qayta yuboring.", "ru": "Сообщение не доставлено, попробуйте позже.",
        "en": "The message was not delivered, please try again later."},
    "from_admin": {"uz": "Administrator:", "ru": "Администратор:", "en": "Administrator:"},
    "approved": {
        "uz": "✅ So'rov #{id} tasdiqlandi: +{amount}.\nBalans: {balance}",
        "ru": "✅ Заявка #{id} одобрена: +{amount}.\nБаланс: {balance}",
        "en": "✅ Request #{id} approved: +{amount}.\nBalance: {balance}"},
    "rejected": {
        "uz": "❌ So'rov #{id} rad etildi.", "ru": "❌ Заявка #{id} отклонена.", "en": "❌ Request #{id} was rejected."},
    "admin_note": {"uz": "Izoh: {note}", "ru": "Комментарий: {note}", "en": "Note: {note}"},
}

OWNER_HELP = ("To'lov boti.\n"
              "• Foydalanuvchiga javob berish: uning xabariga (yoki so'rov kartasiga) Reply qiling — bot javobni "
              "o'z nomidan yuboradi, sizning akkauntingiz ko'rinmaydi.\n"
              "• /karta — Reply qilib yozsangiz, «payment_info» sozlamasidagi to'lov ma'lumoti o'sha odamga boradi.\n"
              "• ✅ / ❌ tugmalari — so'rovni tasdiqlash yoki rad etish.")

MENU_TOPUP = {v for v in T["btn_topup"].values()}
MENU_BALANCE = {v for v in T["btn_balance"].values()}


def lang_of(code: str | None) -> str:
    code = (code or "").lower()
    return "ru" if code.startswith(("ru", "uk", "be", "kk")) else "en" if code.startswith("en") else "uz"


def tr(key: str, lang: str, **kw) -> str:
    text = T[key].get(lang) or T[key]["uz"]
    return text.format(**kw) if kw else text


def site_name(s: dict) -> str:
    return oauth.site_url(s).removeprefix("https://").removeprefix("http://") or "AI Collections"


def menu(lang: str) -> dict:
    return {"keyboard": [[{"text": tr("btn_topup", lang)}, {"text": tr("btn_balance", lang)}]],
            "resize_keyboard": True, "is_persistent": True}


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def mask_email(email: str) -> str:
    """a***i@gmail.com: enough for the owner to recognise their account, little for anyone else."""
    local, at, domain = (email or "").partition("@")
    if not at or not local:
        return "***"
    return f"{local[0]}***{local[-1] if len(local) > 2 else ''}@{domain}"


# --- site side: the one-time link -----------------------------------------------------------------------------------
def make_link(db: Database, user_id: int) -> str:
    """A start parameter for this account: 'pay' when its Telegram is already linked, else a fresh one-time token."""
    row = db.one("SELECT telegram_id FROM users WHERE id=?", (user_id,))
    if row is not None and (row["telegram_id"] or "").strip():
        return "pay"
    token = secrets.token_urlsafe(24)   # 32 characters; Telegram allows up to 64 of [A-Za-z0-9_-]
    t = now()
    with db.tx() as c:
        c.execute("DELETE FROM paybot_links WHERE expires_at < ?", (t - 86400,))
        made = c.execute("SELECT COUNT(*) FROM paybot_links WHERE user_id=? AND created_at > ?",
                         (user_id, t - 3600)).fetchone()[0]
        if made >= LINKS_PER_HOUR:
            raise ApiError(429, "too_many_attempts", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                           "rate_limit_error")
        c.execute("INSERT INTO paybot_links(token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                  (token_hash(token), user_id, t, t + LINK_TTL))
    return token


# --- database helpers (run in the thread pool) ------------------------------------------------------------------------
def _user_by_tg(db: Database, tg_id: str):
    return db.one("SELECT u.id, u.email, u.name, u.status, COALESCE(w.balance, 0) AS balance FROM users u"
                  " LEFT JOIN wallets w ON w.user_id=u.id WHERE u.telegram_id=?", (tg_id,))


def _get_state(db: Database, tg_id: str):
    return db.one("SELECT state, lang FROM paybot_state WHERE telegram_id=?", (tg_id,))


def _set_state(db: Database, tg_id: str, state: str, lang: str) -> None:
    with db.tx() as c:
        c.execute("INSERT INTO paybot_state(telegram_id, state, lang, updated_at) VALUES (?,?,?,?)"
                  " ON CONFLICT (telegram_id) DO UPDATE SET state=excluded.state, lang=excluded.lang,"
                  " updated_at=excluded.updated_at", (tg_id, state, lang, now()))


def _take_amount_state(db: Database, tg_id: str) -> bool:
    """Claims the 'waiting for the amount' state: exactly one of two quick presses creates a request."""
    with db.tx() as c:
        return c.execute("UPDATE paybot_state SET state='', updated_at=? WHERE telegram_id=? AND state='amount'",
                         (now(), tg_id)).rowcount == 1


def _redeem_link(db: Database, digest: str, tg_id: str, name: str, *, confirmed: bool) -> tuple[str, str]:
    """Writes the Telegram id into the account of a one-time link (by the token's sha256). Returns (result, email).

    Unless `confirmed`, a link that would write returns ("confirm", email) and changes nothing.
    """
    t = now()
    with db.tx() as c:
        link = c.execute("SELECT * FROM paybot_links WHERE token_hash=?", (digest,)).fetchone()
        if link is None or link["used_at"] is not None or link["expires_at"] < t:
            return "link_bad", ""
        user = c.execute("SELECT id, email, name, status, telegram_id FROM users WHERE id=?",
                         (link["user_id"],)).fetchone()
        if user is None or user["status"] != "active":
            return "inactive", ""
        current = (user["telegram_id"] or "").strip()
        if current == tg_id:
            c.execute("UPDATE paybot_links SET used_at=? WHERE token_hash=?", (t, link["token_hash"]))
            return "already_linked", user["email"]
        if current:
            return "link_account_taken", ""
        if c.execute("SELECT 1 FROM users WHERE telegram_id=?", (tg_id,)).fetchone() is not None:
            return "link_tg_taken", ""
        if not confirmed:
            return "confirm", user["email"]
        c.execute("UPDATE users SET telegram_id=? WHERE id=?", (tg_id, user["id"]))
        if name and not (user["name"] or "").strip():
            c.execute("UPDATE users SET name=? WHERE id=?", (name[:80], user["id"]))
        c.execute("UPDATE paybot_links SET used_at=? WHERE token_hash=?", (t, link["token_hash"]))
    log.info("paybot: telegram linked to user %s", link["user_id"])
    return "linked", user["email"]


def _take_link_state(db: Database, tg_id: str) -> str | None:
    """Claims the link waiting for "Yes" (its token's sha256): one of two quick presses gets it."""
    with db.tx() as c:
        row = c.execute("SELECT state FROM paybot_state WHERE telegram_id=?", (tg_id,)).fetchone()
        state = (row["state"] if row else "") or ""
        if not state.startswith(LINK_STATE):
            return None
        if c.execute("UPDATE paybot_state SET state='', updated_at=? WHERE telegram_id=? AND state=?",
                     (now(), tg_id, state)).rowcount != 1:
            return None
        return state[len(LINK_STATE):]


def _register(db: Database, tg_id: str, name: str) -> int:
    uid, _bonus, new = oauth.link_or_create(db, provider="telegram", external_id=tg_id, email="", name=name[:80],
                                            ip="", device="telegram-bot", allow_bonus=False)
    if new:
        # The person pressed "Sign up" under the text that links the terms of use.
        with db.tx() as c:
            c.execute("UPDATE users SET terms_version=?, terms_accepted_at=? WHERE id=?", (TERMS_VERSION, now(), uid))
        log.info("paybot: new account %s opened in the bot", uid)
    return uid


def _conversation(db: Database, user_id: int):
    """The request a message from this user belongs to: the open one, else one resolved within FOLLOW_UP."""
    row = db.one("SELECT * FROM topup_requests WHERE user_id=? AND status='pending' ORDER BY id DESC LIMIT 1",
                 (user_id,))
    if row is not None:
        return row
    return db.one("SELECT * FROM topup_requests WHERE user_id=? AND status<>'pending' AND resolved_at>?"
                  " ORDER BY resolved_at DESC LIMIT 1", (user_id, now() - FOLLOW_UP))


def _pending(db: Database, user_id: int):
    return db.one("SELECT * FROM topup_requests WHERE user_id=? AND status='pending' ORDER BY id DESC LIMIT 1",
                  (user_id,))


def _remember(db: Database, chat: str, message_id: int, user_id: int, topup_id: int | None,
              head: bool = False) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM paybot_relay WHERE created_at < ?", (now() - RELAY_KEEP,))
        c.execute("INSERT INTO paybot_relay(chat_id, message_id, user_id, topup_id, is_head, created_at)"
                  " VALUES (?,?,?,?,?,?) ON CONFLICT (chat_id, message_id) DO NOTHING",
                  (chat, message_id, user_id, topup_id, 1 if head else 0, now()))


def _recent_head(db: Database, chat: str, user_id: int) -> int | None:
    """A header for this person sent in the last HEAD_REUSE seconds: later messages reply to it instead of a new one."""
    return db.scalar("SELECT message_id FROM paybot_relay WHERE chat_id=? AND user_id=? AND is_head=1 AND created_at>?"
                     " ORDER BY created_at DESC LIMIT 1", (chat, user_id, now() - HEAD_REUSE), default=None)


def _reply_target(db: Database, chat: str, message_id: int):
    """The user behind a message in the owner's chat: a copied message, or the request card itself."""
    row = db.one("SELECT u.id, u.telegram_id FROM paybot_relay r JOIN users u ON u.id=r.user_id"
                 " WHERE r.chat_id=? AND r.message_id=?", (chat, message_id))
    if row is None:
        row = db.one("SELECT u.id, u.telegram_id FROM topup_requests t JOIN users u ON u.id=t.user_id"
                     " WHERE t.tg_chat_id=? AND t.tg_message_id=?", (chat, message_id))
    return row


def _lang_for_user(db: Database, tg_id: str) -> str:
    row = _get_state(db, tg_id)
    return row["lang"] if row else "uz"


# --- spam limit (per process; the bot runs in the single API process) ------------------------------------------------
class _Limiter:
    def __init__(self):
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        t = time.monotonic()
        q = self.hits[key]
        while q and q[0] <= t - 3600:
            q.popleft()
        if len(q) >= USER_PER_HOUR or sum(1 for x in q if x > t - 60) >= USER_PER_MINUTE:
            return False
        q.append(t)
        return True


def _limiter(app) -> _Limiter:
    lim = getattr(app.state, "paybot_limiter", None)
    if lim is None:
        lim = app.state.paybot_limiter = _Limiter()
    return lim


# --- sending ---------------------------------------------------------------------------------------------------------
async def send(app, s: dict, chat: str, text: str, **extra) -> dict | None:
    return await call(app, bot_token(s), "sendMessage",
                      {"chat_id": chat, "text": text, "disable_web_page_preview": True, **extra})


async def _ask_amount(app, s: dict, db: Database, tg: str, lang: str) -> None:
    minimum = await run_in_threadpool(db.setting_int, "min_topup_micro")
    await run_in_threadpool(_set_state, db, tg, "amount", lang)
    rows = [[{"text": f"{p:,}".replace(",", " "), "callback_data": f"paybot:amt:{p}"} for p in PRESETS[:2]],
            [{"text": f"{p:,}".replace(",", " "), "callback_data": f"paybot:amt:{p}"} for p in PRESETS[2:]]]
    await send(app, s, tg, tr("ask_amount", lang, min=fmt_som(minimum)), reply_markup={"inline_keyboard": rows})


async def _start_topup(app, s: dict, db: Database, tg: str, lang: str, user) -> None:
    open_row = await run_in_threadpool(_pending, db, user["id"])
    if open_row is not None:
        await send(app, s, tg, tr("open_request", lang, id=open_row["id"], amount=fmt_som(open_row["amount"])),
                   reply_markup=menu(lang))
        return
    await _ask_amount(app, s, db, tg, lang)


async def _create(app, s: dict, db: Database, tg: str, lang: str, user, som: int) -> None:
    from .topup_telegram import notify_new

    if not await run_in_threadpool(_take_amount_state, db, tg):
        return   # a second press of the same buttons, or the amount was already given
    try:
        tid = await run_in_threadpool(topups.create, db, user["id"], som * MICRO, "Telegram bot")
    except ApiError as e:
        if e.code == "amount_too_small":   # let the person type another amount
            await run_in_threadpool(_set_state, db, tg, "amount", lang)
        await send(app, s, tg, e.message, reply_markup=menu(lang))
        return
    await send(app, s, tg, tr("created", lang, id=tid, amount=fmt_som(som * MICRO)), reply_markup=menu(lang))
    await notify_new(app, tid)


def _parse_amount(text: str) -> int | None:
    digits = re.sub(r"(?i)\s|so['ʻ‘’`]?m|сум|uzs|[,.'_]", "", text)
    if not digits.isdigit() or len(digits) > 9:
        return None
    value = int(digits)
    return value if 0 < value <= MAX_AMOUNT_SOM else None


# --- incoming updates --------------------------------------------------------------------------------------------------
def is_owner_chat(s: dict, msg: dict) -> bool:
    sender = str((msg.get("from") or {}).get("id", ""))
    return str((msg.get("chat") or {}).get("id", "")) == chat_id(s) and sender in admin_ids(s)


async def handle_message(app, s: dict, msg: dict) -> None:
    if not enabled(s):
        return
    chat = msg.get("chat") or {}
    if is_owner_chat(s, msg):
        await _owner_message(app, s, msg)
    elif chat.get("type") == "private":
        await _user_message(app, s, msg)


async def _user_message(app, s: dict, msg: dict) -> None:
    db: Database = app.state.db
    sender = msg.get("from") or {}
    tg = str(sender.get("id", ""))
    if not tg or sender.get("is_bot"):
        return
    lang = lang_of(sender.get("language_code"))
    text = (msg.get("text") or "").strip()
    user = await run_in_threadpool(_user_by_tg, db, tg)

    if text.startswith("/start"):
        payload = text[6:].strip()
        if payload and START_RE.match(payload):
            digest = token_hash(payload)
            result, email = await run_in_threadpool(_redeem_link, db, digest, tg, oauth.telegram_name(sender),
                                                    confirmed=False)
            if result == "confirm":
                await run_in_threadpool(_set_state, db, tg, LINK_STATE + digest, lang)
                await send(app, s, tg, tr("link_confirm", lang, email=mask_email(email)),
                           reply_markup={"inline_keyboard": [[
                               {"text": tr("btn_link_yes", lang), "callback_data": "paybot:link_yes"},
                               {"text": tr("btn_link_no", lang), "callback_data": "paybot:link_no"}]]})
                return
            await send(app, s, tg, tr(result, lang, email=email) if result in ("linked", "already_linked")
                       else tr(result, lang))
            user = await run_in_threadpool(_user_by_tg, db, tg)
        if user is None:
            await run_in_threadpool(_set_state, db, tg, "", lang)
            await send(app, s, tg, tr("unknown", lang, site=oauth.site_url(s) or site_name(s)),
                       reply_markup={"inline_keyboard": [[{"text": tr("btn_register", lang),
                                                           "callback_data": "paybot:register"}]]})
            return
        await run_in_threadpool(_set_state, db, tg, "", lang)
        if user["status"] != "active":
            await send(app, s, tg, tr("inactive", lang))
            return
        await send(app, s, tg, tr("welcome", lang, name=user["name"] or sender.get("first_name") or "",
                                  site=site_name(s)), reply_markup=menu(lang))
        if payload:   # came from the site's "Pay via the bot" button: go straight to the amount
            await _start_topup(app, s, db, tg, lang, user)
        return

    if user is None:
        await send(app, s, tg, tr("unknown", lang, site=oauth.site_url(s) or site_name(s)),
                   reply_markup={"inline_keyboard": [[{"text": tr("btn_register", lang),
                                                       "callback_data": "paybot:register"}]]})
        return
    if user["status"] != "active":
        await send(app, s, tg, tr("inactive", lang))
        return

    if text in MENU_TOPUP or text == "/topup":
        await _start_topup(app, s, db, tg, lang, user)
        return
    if text in MENU_BALANCE or text == "/balance":
        await send(app, s, tg, tr("balance", lang, balance=fmt_som(user["balance"])), reply_markup=menu(lang))
        return

    state = await run_in_threadpool(_get_state, db, tg)
    if state is not None and state["state"] == "amount" and text and not text.startswith("/"):
        som = _parse_amount(text)
        if som is None:
            await send(app, s, tg, tr("bad_amount", lang))
            return
        await _create(app, s, db, tg, lang, user, som)
        return
    if state is None or state["lang"] != lang:
        await run_in_threadpool(_set_state, db, tg, state["state"] if state else "", lang)

    await _relay_to_owner(app, s, db, tg, lang, user, msg)


async def _relay_to_owner(app, s: dict, db: Database, tg: str, lang: str, user, msg: dict) -> None:
    if not (msg.get("text") or msg.get("photo") or msg.get("document")):
        await send(app, s, tg, tr("unsupported", lang))
        return
    if (msg.get("text") or "").startswith("/"):
        await send(app, s, tg, tr("help", lang), reply_markup=menu(lang))
        return
    if not _limiter(app).allow(tg):
        await send(app, s, tg, tr("slow_down", lang))
        return
    req = await run_in_threadpool(_conversation, db, user["id"])
    owner = chat_id(s)
    payload = {"chat_id": owner, "from_chat_id": tg, "message_id": msg.get("message_id")}
    anchor = req["tg_message_id"] if req is not None and req["tg_message_id"] and str(req["tg_chat_id"]) == owner \
        else await run_in_threadpool(_recent_head, db, owner, user["id"])
    if anchor is None:
        # No request card to hang the message on: a header names the person (the owner sees who it is,
        # the person never sees the owner).
        what = f"So'rov #{req['id']}" if req is not None else "Savol (so'rovsiz)"
        head = await send(app, s, owner, f"✉️ {what} — {user['name'] or user['email']} (id {user['id']}):")
        if head:
            anchor = head["result"]["message_id"]
            await run_in_threadpool(_remember, db, owner, anchor, user["id"], req["id"] if req else None, True)
    if anchor is not None:
        payload["reply_parameters"] = {"message_id": anchor, "allow_sending_without_reply": True}
    data = await call(app, bot_token(s), "copyMessage", payload)
    if data is None:
        await send(app, s, tg, tr("not_delivered", lang))
        return
    await run_in_threadpool(_remember, db, owner, data["result"]["message_id"], user["id"], req["id"] if req else None)


async def _owner_message(app, s: dict, msg: dict) -> None:
    db: Database = app.state.db
    owner = chat_id(s)
    reply_to = msg.get("reply_to_message") or {}
    if not reply_to.get("message_id"):
        await send(app, s, owner, OWNER_HELP)
        return
    target = await run_in_threadpool(_reply_target, db, owner, reply_to["message_id"])
    if target is None:
        await send(app, s, owner, "Bu xabar hech bir foydalanuvchiga bog'lanmagan. "
                                  "Foydalanuvchining xabariga yoki so'rov kartasiga Reply qiling.",
                   reply_parameters={"message_id": msg.get("message_id"), "allow_sending_without_reply": True})
        return
    tg = (target["telegram_id"] or "").strip()
    if not tg:
        await send(app, s, owner, "Bu foydalanuvchi botga ulanmagan (Telegram yo'q) — javob yetkazib bo'lmaydi.",
                   reply_parameters={"message_id": msg.get("message_id"), "allow_sending_without_reply": True})
        return
    lang = await run_in_threadpool(_lang_for_user, db, tg)
    text = (msg.get("text") or "").strip()
    if text.split("@")[0] == "/karta":
        info = (s.get("payment_info") or "").strip()
        if not info:
            await send(app, s, owner, "«payment_info» sozlamasi bo'sh — admin paneldagi sozlamalarda to'ldiring.")
            return
        data = await send(app, s, tg, f"{tr('from_admin', lang)}\n{info}")
    else:
        data = await call(app, bot_token(s), "copyMessage",
                          {"chat_id": tg, "from_chat_id": owner, "message_id": msg.get("message_id")})
    if data is None:
        await send(app, s, owner, "❗ Yetkazilmadi: foydalanuvchi botni to'xtatgan yoki bloklagan bo'lishi mumkin.",
                   reply_parameters={"message_id": msg.get("message_id"), "allow_sending_without_reply": True})
        return
    await call(app, bot_token(s), "setMessageReaction",
               {"chat_id": owner, "message_id": msg.get("message_id"), "reaction": [{"type": "emoji", "emoji": "👍"}]})


async def handle_callback(app, s: dict, cq: dict) -> None:
    db: Database = app.state.db
    token = bot_token(s)
    sender = cq.get("from") or {}
    tg = str(sender.get("id", ""))
    lang = lang_of(sender.get("language_code"))
    msg = cq.get("message") or {}
    m = CALLBACK_RE.match(str(cq.get("data") or ""))
    await call(app, token, "answerCallbackQuery", {"callback_query_id": cq.get("id")})
    if m is None or not tg or not enabled(s) or str((msg.get("chat") or {}).get("id", "")) != tg:
        return   # bot buttons live only in the person's own private chat
    action = m.group(1)
    user = await run_in_threadpool(_user_by_tg, db, tg)

    if action == "register":
        if user is None:
            try:
                await run_in_threadpool(_register, db, tg, oauth.telegram_name(sender))
            except ApiError as e:
                await send(app, s, tg, tr("registration_closed", lang) if e.code == "registration_closed"
                           else e.message)
                return
            await send(app, s, tg, tr("registered", lang, site=oauth.site_url(s) or site_name(s)))
            user = await run_in_threadpool(_user_by_tg, db, tg)
        await run_in_threadpool(_set_state, db, tg, "", lang)
        await send(app, s, tg, tr("welcome", lang, name=user["name"] or sender.get("first_name") or "",
                                  site=site_name(s)), reply_markup=menu(lang))
        return

    if action in ("link_yes", "link_no"):
        if msg.get("message_id"):
            await call(app, token, "editMessageReplyMarkup",
                       {"chat_id": tg, "message_id": msg["message_id"], "reply_markup": {"inline_keyboard": []}})
        digest = await run_in_threadpool(_take_link_state, db, tg)
        if digest is None:
            return   # already answered, or the bot asked nothing
        if action == "link_no":
            await send(app, s, tg, tr("link_cancelled", lang))
            return
        result, email = await run_in_threadpool(_redeem_link, db, digest, tg, oauth.telegram_name(sender),
                                                confirmed=True)
        await send(app, s, tg, tr(result, lang, email=email) if result in ("linked", "already_linked")
                   else tr(result, lang))
        user = await run_in_threadpool(_user_by_tg, db, tg)
        if user is None or user["status"] != "active":
            return
        await send(app, s, tg, tr("welcome", lang, name=user["name"] or sender.get("first_name") or "",
                                  site=site_name(s)), reply_markup=menu(lang))
        # came from the site's "Pay via the bot" button: go straight to the amount
        await _start_topup(app, s, db, tg, lang, user)
        return

    if user is None:
        return
    if user["status"] != "active":
        await send(app, s, tg, tr("inactive", lang))
        return
    if action == "topup":
        await _start_topup(app, s, db, tg, lang, user)
        return
    # amt:<so'm>
    if msg.get("message_id"):
        await call(app, token, "editMessageReplyMarkup",
                   {"chat_id": tg, "message_id": msg["message_id"], "reply_markup": {"inline_keyboard": []}})
    await _create(app, s, db, tg, lang, user, int(action.split(":")[1]))


# --- outcome to the person ---------------------------------------------------------------------------------------------
def _claim_outcome(db: Database, topup_id: int):
    """The resolved request and its owner's Telegram, once per request (None when already told or not resolved)."""
    with db.tx() as c:
        row = c.execute("SELECT t.id, t.status, t.amount, t.admin_note, u.telegram_id, COALESCE(w.balance, 0) AS balance"
                        " FROM topup_requests t JOIN users u ON u.id=t.user_id"
                        " LEFT JOIN wallets w ON w.user_id=t.user_id WHERE t.id=?", (topup_id,)).fetchone()
        if row is None or row["status"] == "pending" or not (row["telegram_id"] or "").strip():
            return None
        if c.execute("UPDATE topup_requests SET tg_user_notified_at=? WHERE id=? AND tg_user_notified_at IS NULL",
                     (now(), topup_id)).rowcount != 1:
            return None
        return row


async def notify_resolved(app, topup_id: int) -> None:
    """Tells the person the outcome of a request through the bot. Never raises."""
    try:
        db: Database = app.state.db
        s = await run_in_threadpool(db.get_settings)
        if not enabled(s):
            return
        row = await run_in_threadpool(_claim_outcome, db, topup_id)
        if row is None:
            return
        tg = row["telegram_id"].strip()
        lang = await run_in_threadpool(_lang_for_user, db, tg)
        if row["status"] == "approved":
            text = tr("approved", lang, id=row["id"], amount=fmt_som(row["amount"]), balance=fmt_som(row["balance"]))
        else:
            text = tr("rejected", lang, id=row["id"])
        if row["admin_note"]:
            text += "\n" + tr("admin_note", lang, note=row["admin_note"])
        await send(app, s, tg, text)
    except Exception as e:  # noqa: BLE001 - the request is already resolved
        log.warning("paybot outcome not sent: %s", type(e).__name__)
