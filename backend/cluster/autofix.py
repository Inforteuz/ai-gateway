"""Clear known onboarding screens and non-sensitive notices on managed tabs."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from . import cdp

log = logging.getLogger("cluster.autofix")
MAX_STEPS = 6
STEP_WAIT = 2.5

# Keep the actual DOM nodes in the snapshot so a replacement with the same label
# cannot inherit permission to receive the click.
_INSPECT_JS = r"""
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = (e) => e.checkVisibility({visibilityProperty: true, opacityProperty: true})
    && e.getBoundingClientRect().width >= 4 && e.getBoundingClientRect().height >= 4;
  const containers = [...document.querySelectorAll('dialog[open], [role="dialog"], [role="alertdialog"], [aria-modal="true"], mat-dialog-container')].filter(visible);
  const dialogs = containers.filter((e) => !containers.some((other) => e !== other && e.contains(other)));
  const dialog = dialogs.length === 1 ? dialogs[0] : null;
  const inspect = (e) => {
    const box = e.type === 'checkbox' || e.getAttribute('role') === 'checkbox';
    const owner = box && (e.labels?.[0] || e.closest('label') || e.parentElement);
    const label = clean(owner?.innerText || e.innerText || e.getAttribute('aria-label') || e.value || e.title);
    return {
      kind: box ? 'checkbox' : (e.href ? 'link' : 'button'), label, href: e.href || '',
      checked: box && (e.checked || e.getAttribute('aria-checked') === 'true'),
      disabled: e.matches(':disabled') || !!e.closest('[inert], [aria-disabled="true"]'),
      in_dialog: !!dialog?.contains(e),
    };
  };
  const context = () => ({
    url: location.href, dialog: dialogs.length > 0,
    dialog_text: clean(dialog?.innerText).slice(0, 3000),
    text: clean(document.body?.innerText).slice(0, 3000),
    blocked: [...document.querySelectorAll('input[type="password"], input[autocomplete="one-time-code"], iframe[src*="bframe"]')].some(visible),
  });
"""
READ_JS = r"""(() => {""" + _INSPECT_JS + r"""
  const nodes = [...(dialog ?? document).querySelectorAll('button, [role="button"], a[href], input[type="checkbox"], [role="checkbox"], input[type="submit"]')]
    .filter(visible).slice(0, 60);
  const items = nodes.map((e, i) => ({...inspect(e), i}));
  const state = context();
  window.smartfaceAutofixSnapshot = {nodes, items, state, dialog};
  return {...state, items};
})()"""
CLICK_JS = r"""((i, fallback = false) => {""" + _INSPECT_JS + r"""
  const snapshot = window.smartfaceAutofixSnapshot;
  const e = snapshot?.nodes[i];
  if (!e?.isConnected || dialog !== snapshot.dialog) return null;
  const current = context();
  if (current.blocked || JSON.stringify(current) !== JSON.stringify(snapshot.state)) return null;
  const check = () => {
    const item = inspect(e);
    return e.isConnected && visible(e) && !item.disabled
      && Object.keys(item).every((key) => item[key] === snapshot.items[i][key]);
  };
  if (!check()) return null;
  e.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
  if (!check()) return null;
  const r = e.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const hit = document.elementFromPoint(x, y);
  // Icons and spans inside a button are part of that same control.
  if (!hit || !e.contains(hit) || (e !== hit && hit.closest('button, a, input, [role="button"], [role="checkbox"]') !== e)) return null;
  if (fallback) {
    if (snapshot.retried) return null;
    snapshot.retried = true;
    e.click();
    return true;
  }
  return {x, y};
})"""

_LOGIN_HOSTS = ("accounts.google.com", "auth.openai.com", "login.live.com", "appleid.apple.com")
_LOGIN_PATH = re.compile(r"/(log-?in|sign-?in|signup|sign-?up|auth|challenge|verify|password)\b", re.I)
_LOGIN_TEXT = re.compile(r"\b(sign in|log in|enter your password|verify it'?s you)\b|войдите|войти в аккаунт|введите пароль", re.I)
_CAPTCHA = re.compile(r"captcha|i'?m not a robot|verify you are human|подтвердите, что вы не робот|я не робот", re.I)
_RESTRICTED = re.compile(
    r"age-restricted|только с 18|only.*18 (years|or older)|account (has been )?(suspended|disabled|restricted)|"
    r"аккаунт (заблокирован|отключ)|suspended until", re.I)
DENY = re.compile(
    r"sign ?out|log ?out|sign ?in|log ?in|delete|remove|erase|buy|purchase|subscribe|subscription|upgrade|"
    r"\bpay\b|payment|billing|checkout|cancel plan|report|share|invite|download|install|"
    r"switch account|add account|password|captcha|age verification|"
    r"выйти|войти|удалить|купить|оплат|подписк|поделиться|скачать|пароль|"
    r"chiqish|kirish|o'chirish|o‘chirish|sotib|to'lov|obuna|parol", re.I)
_SENSITIVE_DIALOG = re.compile(r"payment|billing|checkout|subscription|verify your age|оплат|подписк|возраст", re.I)


@dataclass(frozen=True)
class Screen:
    phrase: re.Pattern
    buttons: frozenset[str]
    boxes: frozenset[str] = frozenset()


FLOW_CONSENT = Screen(
    re.compile(r"experience and shape ai tools", re.I),
    frozenset({"next", "continue", "далее", "продолжить", "keyingi"}),
    frozenset({"i agree to the terms of service", "я принимаю условия использования"}),
)
CHAT_MEMORY = Screen(
    re.compile(r"introducing memory|memory is on|chatgpt can now remember|настройка памяти|память включена", re.I),
    frozenset({"got it", "close", "dismiss", "понятно", "закрыть", "tushunarli", "yopish"}),
)
# Qwen's video promo (2026-12-08, #7 #12 #14 after the VM restart): "Create videos up to 45 seconds
# with HappyWan ... [Close] [Not now] [Try now]". Only "Not now": "Try now" opens the video product.
QWEN_VIDEO_PROMO = Screen(
    re.compile(r"create videos up to \d+ seconds|happywan is the world", re.I),
    frozenset({"not now", "не сейчас", "hozir emas"}),
)
# ChatGPT's offer of a trial (2026-12-24, #10: "Claim your free month of ChatGPT Plus ... [Try Plus
# for $0] [Close dialog]") kept a healthy account out of work. It names a subscription, so it is
# recognised by its own words; only its close button is allowed, never the offer.
CHAT_PLUS_PROMO = Screen(
    re.compile(r"free month of chatgpt|try (chatgpt )?(plus|go|pro) for|get (chatgpt )?(plus|go) free", re.I),
    frozenset({"close dialog", "close", "not now", "maybe later", "no thanks", "закрыть", "не сейчас"}),
)
# Offers whose text would otherwise read as a payment dialog
PROMOS = (CHAT_PLUS_PROMO,)
# Any other notice may be DECLINED, on every provider (owner's call 2026-12-24: more automatic
# recovery): one of these buttons only, the most explicit refusal first. They accept nothing. A
# dialog that asks for something - an agreement, a permission, a choice, a text - stays with the owner.
DECLINE = ("not now", "maybe later", "no thanks", "no, thanks", "skip", "dismiss", "close dialog", "close",
           "не сейчас", "позже", "нет, спасибо", "пропустить", "закрыть", "hozir emas", "keyinroq", "yopish")
_ASKS = re.compile(
    r"\bterms\b|\bpolic(y|ies)\b|privacy|consent|\bagree|permission|\baccept|acknowledge|\bverify|confirm|"
    r"unsaved|discard|\bdelete|suspicious|unusual activity|security|"
    r"услови|политик|конфиденц|соглас|соглаш|разреш|принять|принима|подтверд|безопасност|удал|"
    r"shartlar|maxfiylik|rozilik|ruxsat|tasdiq|xavfsizlik", re.I)
# Each provider starts with no permissions until a screen and its controls are verified.
DIALOGS = {
    "flow": (FLOW_CONSENT,),
    "chatgpt": (CHAT_MEMORY, CHAT_PLUS_PROMO),
    "gemini": (),
    "qwen": (QWEN_VIDEO_PROMO,),
    "deepseek": (),
    "grok": (),
    "venice": (),
}
FLOW_ENTRY = "create with google flow"


def _host(url: str) -> str:
    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def owner_only(state: dict, site_ok) -> str | None:
    url = state.get("url") or ""
    text = state.get("dialog_text") or state.get("text") or ""
    if _host(url) in _LOGIN_HOSTS or _LOGIN_PATH.search(urlparse(url).path):
        return "login"
    if _CAPTCHA.search(text):
        return "captcha"
    if _RESTRICTED.search(url) or _RESTRICTED.search(text):
        return "restricted"
    if not site_ok(url):
        return "off_site"
    flow_entry = (not state.get("dialog") and urlparse(url).path.rstrip("/") == "/about"
                  and FLOW_ENTRY in text.casefold())
    if state.get("blocked") or (_LOGIN_TEXT.search(text) and not flow_entry):
        return "login"
    if state.get("dialog") and _SENSITIVE_DIALOG.search(text):
        return "sensitive_dialog"
    return None


def allowed(item: dict, page_url: str) -> bool:
    if item.get("disabled") or DENY.search(item.get("label") or ""):
        return False
    if item.get("kind") == "link":
        dest, page = urlparse(item["href"]), urlparse(page_url)
        return (dest.scheme == page.scheme and dest.netloc == page.netloc
                and not (_LOGIN_PATH.search(dest.path) or _RESTRICTED.search(dest.path) or DENY.search(dest.path)))
    return item.get("kind") == "button" or (item.get("kind") == "checkbox" and not item.get("checked"))


def promo(model: str, state: dict) -> bool:
    """A known offer whose only allowed control is its refusal."""
    text = state.get("dialog_text") or ""
    return bool(state.get("dialog")) and any(
        screen in PROMOS and screen.phrase.search(text) for screen in DIALOGS.get(model, ()))


def declinable(state: dict, items: list[dict]) -> list[dict]:
    """The one refusal button of a notice nobody has described yet; [] when it asks for anything."""
    text = state.get("dialog_text") or ""
    if not text or _ASKS.search(text) or any(
            item.get("in_dialog") and item.get("kind") == "checkbox" for item in state.get("items", [])):
        return []
    inside = {item["label"].casefold(): item for item in reversed(items)
              if item.get("in_dialog") and item["kind"] == "button"}
    return next(([inside[label]] for label in DECLINE if label in inside), [])


def candidates(model: str, state: dict) -> tuple[list[dict], str | None]:
    url = state["url"]
    items = [item for item in state.get("items", []) if allowed(item, url)]
    if not state.get("dialog"):
        if model == "flow" and urlparse(url).path.rstrip("/") == "/about":
            return [item for item in items if item["kind"] in ("link", "button")
                    and item["label"].casefold() == FLOW_ENTRY], ""
        return [], None
    for screen in DIALOGS.get(model, ()):
        match = screen.phrase.search(state.get("dialog_text") or "")
        if match:
            inside = [item for item in items if item.get("in_dialog")]
            boxes = [item for item in inside if item["kind"] == "checkbox" and item["label"].casefold() in screen.boxes]
            buttons = [item for item in inside if item["kind"] == "button" and item["label"].casefold() in screen.buttons]
            return boxes or buttons, match.group()
    if model in DIALOGS and (found := declinable(state, items)):
        return found, ""
    return [], None


async def pick_by_ai(items: list[dict], dialog_text: str, ai: dict | None) -> dict | None:
    if not ai or not all(ai.get(key) for key in ("url", "key", "model")):
        return None
    # Only the matched public notice phrase and exact allowlisted labels cross the boundary.
    listing = "\n".join(f"{item['i']}: {item['label']}" for item in items)
    body = {"model": ai["model"], "max_tokens": 60, "temperature": 0, "messages": [
        {"role": "system", "content": 'Select a safe dismissal or continuation. Return JSON {"click": number or null}.'},
        {"role": "user", "content": f"{dialog_text}\n\n{listing}"},
    ]}
    try:
        async with asyncio.timeout(10), httpx.AsyncClient() as client:
            response = await client.post(ai["url"].rstrip("/") + "/chat/completions", json=body,
                                         headers={"Authorization": "Bearer " + ai["key"]})
            response.raise_for_status()
            choice = json.loads(response.json()["choices"][0]["message"]["content"]).get("click")
    except Exception as exc:
        log.warning("autofix: model call failed: %s", type(exc).__name__)
        return None
    return next((item for item in items if type(choice) is int and item["i"] == choice), None)


async def run(ws, model: str, adapter, site_ok, ai: dict | None = None) -> dict:
    clicks = []

    async def usable():
        healthy, why = await adapter.check_session(ws, recover=False)
        if healthy and hasattr(adapter, "page_notice"):
            notice = await adapter.page_notice(ws)
            if notice and notice.get("kind") == "dialog":
                return False, "dialog"
        return healthy, why

    reason = "too_many_steps"
    for _ in range(MAX_STEPS):
        healthy, why = await usable()
        if healthy:
            return {"ok": True, "reason": "ok", "clicks": clicks}
        if why in {"login", "login_required", "captcha", "flow_restricted"}:
            reason = {"login_required": "login", "flow_restricted": "restricted"}.get(why, why)
            break
        state = await cdp.evaluate(ws, READ_JS, timeout=10)
        if not isinstance(state, dict):
            reason = "page_unreadable"
            break
        stop = owner_only(state, site_ok)
        if stop and not (stop == "sensitive_dialog" and promo(model, state)):
            reason = stop
            break
        items, phrase = candidates(model, state)
        if phrase is None:
            reason = "unknown_screen"
            break
        item = items[0] if len(items) == 1 else None
        by = "rule"
        if item is None and phrase and len(items) > 1:
            item, by = await pick_by_ai(items, phrase, ai), "ai"
        if item is None:
            reason = "no_allowed_action"
            break
        point = await cdp.evaluate(ws, f"{CLICK_JS}({item['i']})", timeout=5)
        if not isinstance(point, dict):
            reason = "element_changed_or_covered"
            break
        await cdp.click_at(ws, point["x"], point["y"], move=False)
        clicks.append({"label": item["label"], "by": by})
        log.info("autofix %s: clicked %r (%s)", model, item["label"], by)
        await asyncio.sleep(STEP_WAIT)
        # Background tabs sometimes drop mouse input. The DOM retry runs the
        # same identity, permission and hit checks, with the original snapshot.
        try:
            retried = await cdp.evaluate(ws, f"{CLICK_JS}({item['i']}, true)", timeout=5)
        except RuntimeError:
            retried = None  # navigation may destroy the evaluation context
        if retried is True:
            await asyncio.sleep(STEP_WAIT)
            if await cdp.evaluate(ws, f"{CLICK_JS}({item['i']})", timeout=5):
                reason = "no_effect"
                break
    else:
        healthy, _ = await usable()
        if healthy:
            return {"ok": True, "reason": "ok", "clicks": clicks}
    return {"ok": False, "reason": reason, "clicks": clicks}
