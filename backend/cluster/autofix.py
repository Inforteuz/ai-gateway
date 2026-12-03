"""Clears simple first-run screens on a tab by itself (owner's call 2026-12-03).

Flow's marketing page ("Create with Google Flow"), its first-run consent ("Next", "Got it"),
a provider notice with one "OK": the owner was asked to open VNC for each of them. Here the
cluster clicks through them, one element at a time:

1. read the page: URL, a short text, the clickable elements (buttons, same-site links, checkboxes);
2. stop at once on what only the owner may do: a sign-in or password page, a bot check, an age or
   account restriction, a page of another site;
3. pick an element: a known safe label first ("Next", "Accept", "Принять"...), else one call to
   a language model given only the page text and the element list;
4. click it with a real mouse event, wait, read again — at most MAX_STEPS clicks — and stop as
   soon as the adapter's own session check says the tab is usable.

Never typed: text, passwords, codes. Never clicked: sign-in/out, pay, subscribe, delete, share,
another site's link. Optional marketing/research boxes are left unticked.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from . import cdp

log = logging.getLogger("cluster.autofix")

MAX_STEPS = 6
STEP_WAIT = 2.5

# Each visible clickable element gets data-sf-af="<index>" so the click hits exactly what was read.
READ_JS = r"""(() => {
  const clean = (t) => String(t || '').replace(/\s+/g, ' ').trim();
  const vis = (e) => {
    const r = e.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.top > innerHeight * 3) return false;
    const s = getComputedStyle(e);
    return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0.05;
  };
  document.querySelectorAll('[data-sf-af]').forEach((e) => e.removeAttribute('data-sf-af'));
  const dialogs = [...document.querySelectorAll('dialog[open], [role="dialog"], [role="alertdialog"], [aria-modal="true"], mat-dialog-container')].filter(vis);
  const sel = 'button, [role="button"], a[href], input[type="checkbox"], [role="checkbox"], input[type="submit"]';
  const items = [];
  for (const e of document.querySelectorAll(sel)) {
    if (!vis(e) || items.length >= 60) continue;
    const tag = e.tagName.toLowerCase();
    const box = tag === 'input' && e.type === 'checkbox' || e.getAttribute('role') === 'checkbox';
    let label = clean(e.innerText || e.getAttribute('aria-label') || e.value || e.title || '');
    if (box) {
      const own = e.closest('label') || (e.id && document.querySelector('label[for="' + e.id + '"]')) || e.parentElement;
      label = clean((own && own.innerText) || e.getAttribute('aria-label') || '');
    }
    if (!label && !box) continue;
    let href = '';
    if (tag === 'a') { try { href = new URL(e.getAttribute('href'), location.href).href; } catch (x) { continue; } }
    const i = items.length;
    e.setAttribute('data-sf-af', String(i));
    items.push({
      i, kind: box ? 'checkbox' : (tag === 'a' ? 'link' : 'button'), label: label.slice(0, 120), href,
      checked: box ? (e.checked === true || e.getAttribute('aria-checked') === 'true') : null,
      disabled: !!(e.disabled || e.getAttribute('aria-disabled') === 'true'),
      in_dialog: dialogs.some((d) => d.contains(e)),
    });
  }
  const text = clean((dialogs[0] && dialogs[0].innerText) || '') + ' ' + clean(document.body ? document.body.innerText : '');
  return {url: location.href, text: text.slice(0, 1500), dialog: dialogs.length > 0, items};
})()"""

CLICK_JS = r"""((i, label) => {
  const e = document.querySelector('[data-sf-af="' + i + '"]');
  if (!e) return null;
  const clean = (t) => String(t || '').replace(/\s+/g, ' ').trim();
  const own = clean(e.innerText || e.getAttribute('aria-label') || e.value || e.title || '');
  if (label && own && !label.startsWith(own.slice(0, 40)) && !own.startsWith(label.slice(0, 40))
      && e.getAttribute('role') !== 'checkbox' && e.type !== 'checkbox') return null;
  e.scrollIntoView({block: 'center', inline: 'center'});
  const r = e.getBoundingClientRect();
  return {x: r.left + r.width / 2, y: r.top + r.height / 2};
})"""

# The owner's job, never the cluster's: stop and report.
_LOGIN_HOSTS = ("accounts.google.com", "auth.openai.com", "login.live.com", "appleid.apple.com")
_LOGIN_PATH = re.compile(r"/(log-?in|sign-?in|signup|sign-?up|auth|challenge|verify|password)\b", re.I)
_LOGIN_TEXT = re.compile(r"\b(sign in|log in|enter your password|verify it'?s you|войдите|войти в аккаунт|введите пароль)\b", re.I)
_CAPTCHA_TEXT = re.compile(r"(captcha|i'?m not a robot|verify you are human|подтвердите, что вы не робот|я не робот)", re.I)
_RESTRICTED = re.compile(r"(age-restricted|только с 18|only.*18 (years|or older)|account (has been )?(suspended|disabled|restricted)|"
                         r"аккаунт (заблокирован|отключ)|suspended until)", re.I)

# Never clicked, whatever the page or the model says.
DENY = re.compile(
    r"(sign ?out|log ?out|sign ?in|log ?in|delete|remove|erase|buy|purchase|subscribe|subscription|upgrade|"
    r"\bpay\b|payment|billing|checkout|cancel plan|report|share|invite|download|install|uninstall|"
    r"switch account|add account|change password|"
    r"выйти|войти|удалить|купить|оплат|подписк|поделиться|скачать|"
    r"chiqish|kirish|o'chirish|o‘chirish|sotib|to'lov|obuna)", re.I)
# Optional opt-ins are left as they are (privacy first).
OPTIONAL_BOX = re.compile(r"(marketing|research|newsletter|updates|offers|emails?|tips|маркетинг|исследован|рассылк|новост)", re.I)
REQUIRED_BOX = re.compile(r"(terms|agree|i accept|policy|условия|соглаш|принимаю|shartlar|roziman)", re.I)

# Known safe first-run labels, most specific first.
SAFE = [re.compile(p, re.I) for p in (
    r"^create with google flow$", r"^(get started|start creating|start now|let'?s go|try it now|try now)$",
    r"^(i agree|agree|agree (and|&) continue|accept|accept all|i accept|accept and continue)$",
    r"^(принять|принимаю|согласен|согласна|принять и продолжить|qabul qilish|roziman)$",
    r"^(continue|next|done|finish|got it|ok|okay|close|dismiss|skip|not now|no thanks|maybe later)$",
    r"^(продолжить|далее|готово|понятно|ок|закрыть|пропустить|не сейчас|нет, спасибо|позже)$",
    r"^(davom etish|keyingi|tayyor|tushunarli|yopish|o'tkazib yuborish|keyinroq)$",
)]


def _host(url: str) -> str:
    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def owner_only(state: Dict[str, Any], site_ok) -> Optional[str]:
    """Why this page is the owner's to handle ("login", "captcha", "restricted", "off_site"), or None."""
    url, text = state.get("url") or "", state.get("text") or ""
    host = _host(url)
    if host in _LOGIN_HOSTS or _LOGIN_PATH.search(urlparse(url).path or ""):
        return "login"
    if _CAPTCHA_TEXT.search(text):
        return "captcha"
    if _RESTRICTED.search(url) or _RESTRICTED.search(text):
        return "restricted"
    if not site_ok(url):
        return "off_site"
    if _LOGIN_TEXT.search(text) and not state.get("dialog") and not any(SAFE[0].search(i["label"]) for i in state.get("items") or []):
        return "login"
    return None


def allowed(item: Dict[str, Any], page_url: str) -> bool:
    if item.get("disabled") or DENY.search(item.get("label") or ""):
        return False
    if item.get("kind") == "link":
        if _host(item.get("href") or "") != _host(page_url):
            return False          # another site: never followed
    if item.get("kind") == "checkbox":
        # Only an unticked box that the terms need; opt-ins stay as they are
        label = item.get("label") or ""
        return not item.get("checked") and bool(REQUIRED_BOX.search(label)) and not OPTIONAL_BOX.search(label)
    return True


def pick_by_rule(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A required terms box first, then the most specific safe label (dialog elements before page ones)."""
    url = state.get("url") or ""
    items = [i for i in state.get("items") or [] if allowed(i, url)]
    boxes = [i for i in items if i["kind"] == "checkbox"]
    if boxes:
        return boxes[0]
    for rx in SAFE:
        hits = [i for i in items if i["kind"] != "checkbox" and rx.search(i["label"].strip())]
        hits.sort(key=lambda i: (not i.get("in_dialog"), i["i"]))
        if hits:
            return hits[0]
    return None


AI_SYSTEM = (
    "You clear first-run, onboarding, consent and notice screens of an AI web app in a browser, so that "
    "the app's normal home page becomes usable. You get the page text and a numbered list of clickable "
    "elements. Answer with JSON only: {\"click\": <number or null>, \"why\": \"<short>\"}. "
    "Pick the ONE element that moves past the screen (accept the terms, continue, open the app, close a notice). "
    "Answer null when nothing like that is on the page or the page wants a sign-in, password, code, payment, "
    "subscription, captcha or age check. Never pick sign in/out, delete, buy, subscribe, share, settings or "
    "another site's link. Leave optional marketing, research and email opt-ins unticked."
)


async def pick_by_ai(state: Dict[str, Any], model: str, ai: Optional[Dict[str, str]], purpose: str) -> Optional[Dict[str, Any]]:
    """One language-model call; its answer is checked against the same deny rules."""
    if not ai or not ai.get("url") or not ai.get("key") or not ai.get("model"):
        return None
    url = state.get("url") or ""
    items = [i for i in state.get("items") or [] if allowed(i, url)]
    if not items:
        return None
    listing = "\n".join(f"{i['i']}: [{i['kind']}{', in dialog' if i.get('in_dialog') else ''}] {i['label']}" for i in items)
    user = (f"App: {model}. Goal: {purpose}.\nURL: {url}\nPage text: {state.get('text', '')[:1200]}\n\n"
            f"Clickable elements:\n{listing}")
    body = {"model": ai["model"], "max_tokens": 200, "temperature": 0,
            "messages": [{"role": "system", "content": AI_SYSTEM}, {"role": "user", "content": user}]}
    try:
        async with httpx.AsyncClient(timeout=40.0) as client:
            r = await client.post(ai["url"].rstrip("/") + "/chat/completions", json=body,
                                  headers={"Authorization": "Bearer " + ai["key"]})
        content = ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        m = re.search(r"\{.*\}", content, re.S)
        choice = json.loads(m.group(0)).get("click") if m else None
    except Exception as e:
        log.warning("autofix: model call failed: %s", type(e).__name__)
        return None
    if not isinstance(choice, int):
        return None
    return next((i for i in items if i["i"] == choice), None)


async def _unchanged(ws, before: Dict[str, Any]) -> bool:
    """Same URL and text as before the click (a read error means the page moved on)."""
    try:
        now = await cdp.evaluate(ws, "({url: location.href, text: (document.body ? document.body.innerText : '')"
                                     ".replace(/\\s+/g, ' ').trim().slice(0, 1500)})", timeout=5)
    except Exception:
        return False
    if not isinstance(now, dict):
        return False
    return now.get("url") == before.get("url") and (now.get("text") or "")[:600] in (before.get("text") or "")


async def run(ws, model: str, adapter, site_ok, ai: Optional[Dict[str, str]] = None,
              purpose: str = "reach the app's normal home page") -> Dict[str, Any]:
    """Click through the screens on an open tab connection. Returns
    {"ok", "reason", "clicks": [{"label", "by"}]} — ok means the adapter's session check passed."""
    clicks: List[Dict[str, str]] = []
    reason = "nothing_to_click"

    async def usable():
        healthy, why = await adapter.check_session(ws, recover=False)
        if healthy:
            # A notice over a healthy page (ChatGPT's memory notice) still blocks every request
            notice = await adapter.page_notice(ws) if hasattr(adapter, "page_notice") else None
            if notice and notice.get("kind") == "dialog":
                return False, "dialog"
        return healthy, why

    for _ in range(MAX_STEPS):
        healthy, why = await usable()
        if healthy:
            return {"ok": True, "reason": "ok", "clicks": clicks}
        state = await cdp.evaluate(ws, READ_JS, timeout=10)
        if not isinstance(state, dict):
            return {"ok": False, "reason": "page_unreadable", "clicks": clicks}
        stop = owner_only(state, site_ok)
        if stop:
            return {"ok": False, "reason": stop, "clicks": clicks}
        item, by = pick_by_rule(state), "rule"
        if item is None:
            item, by = await pick_by_ai(state, model, ai, purpose), "ai"
        if item is None:
            reason = f"nothing_to_click:{why}"
            break
        point = await cdp.evaluate(ws, f"{CLICK_JS}({item['i']}, {json.dumps(item['label'])})", timeout=5)
        if not isinstance(point, dict):
            reason = "element_gone"
            break
        await asyncio.sleep(0.3)
        await cdp.click_at(ws, point["x"], point["y"])
        clicks.append({"label": item["label"][:60], "by": by})
        log.warning("autofix %s: clicked %r (%s) on %s", model, item["label"][:60], by, state.get("url", "")[:80])
        await asyncio.sleep(STEP_WAIT)
        if await _unchanged(ws, state):
            # A background tab may drop CDP mouse input (prod #10, 2026-12-03: six clicks on
            # "Create with Google Flow" did nothing, element.click() navigated at once).
            try:
                await cdp.evaluate(ws, f"(() => {{ const e = document.querySelector('[data-sf-af=\"{item['i']}\"]'); "
                                       f"if (e) e.click(); return !!e; }})()", timeout=5)
            except RuntimeError:
                pass                       # the page navigated during the click: that is the effect
            await asyncio.sleep(STEP_WAIT)
            if await _unchanged(ws, state):
                reason = "no_effect"
                break
    else:
        reason = "too_many_steps"
    healthy, _ = await usable()
    return {"ok": bool(healthy), "reason": "ok" if healthy else reason, "clicks": clicks}
