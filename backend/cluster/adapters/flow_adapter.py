"""Google Flow (flow.google.com): video generation, not chat.

Measured 2026-11-12 with a free account in the browser:
  * the Gemini app's own "Создание видео" tool is locked on the free tier (upgrade
    prompt), but Flow gives every account a daily allowance of 50 "bonus" credits,
    refreshed once a day; Veo 3.1 Lite costs 10 per 8 s 720p clip (about 5 a day);
  * a project page has an agent chat on the right (`[contenteditable]` labelled
    "Что вы хотите создать?" / "What do you want to create?"). The agent turns the
    prompt into a generation and, unless the project setting "Подтверждать перед
    созданием" is "Никогда", asks "Сгенерировать 1 видео за бонусы (10)?" with an
    "Одобрить" button. No credit is spent and nothing is generated before approval;
  * results are tiles (`flow-grid-tile-container`, newest first) that show a
    percentage while rendering, ~45-60 s for Veo 3.1 Lite. Opening a tile goes to
    `/project/<id>/edit/<uuid>`; its scene editor (a canvas, no <video>) loads the mp4
    from a signed `https://flow-content.google/video/<uuid>?Expires=...` URL valid for
    ~6 h, which can be fetched inside the page (720p, ~5 MB);
  * the composer "+" opens a media picker with "Загрузить" (upload) and
    "Добавить в запрос" (use in the prompt) — how an image becomes the first frame.
The site uses reCAPTCHA; requests stay sequential per tab and we never solve
challenges.

Flow is NEVER given chat requests: `caps.chat` is False and the balancer filters it
out (see `ClusterBalancer.pick_candidates`).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import shutil
import struct
import tempfile
import time
from datetime import datetime, timezone
from typing import Optional

import websockets

from .. import cdp
from .. import settings as cfg
from .base_adapter import BaseAIAdapter, Capabilities

log = logging.getLogger("cluster.flow")

COMPOSER = ('[contenteditable="true"][aria-label*="создать"], [contenteditable="true"][aria-label*="create"], '
            '[contenteditable="true"]')
APPROVE = ["Одобрить", "Approve"]
# Preferred: approves this one and every later generation in the project (no confirmation round trip)
APPROVE_ALWAYS = ["Всегда одобрять в проекте", "Always approve in project", "Always approve in this project"]
NO_CREDITS = ["недостаточно бонус", "not enough credit", "out of credits", "сменить тарифный план", "upgrade your plan"]
UPLOAD = ["Загрузить", "Upload", "Upload media"]
# The agent says in its own, ever-changing words that an account cannot pay, so the two numbers are compared
# instead of the sentence. Both seen on 2026-12-22: "You need 24 credits for an 8s 720p video with Omni 1.2 Flash,
# but you have 16 credits remaining (refreshes 2026-12-22 21:18 UTC)" and "This generation requires 24 credits,
# but you only have 4 credits remaining (refreshing 2026-12-22 21:55 UTC)".
SHORT_OF_CREDITS = re.compile(r"\b(\d+) credits?\b.{0,200}?\bhave (?:only |just )?(\d+) (?:\w+ )?credits?\b"
                              r"(?:.{0,60}?\brefresh\w*[^\d.]{0,20}(\d{4}-\d\d-\d\d \d\d:\d\d) utc)?", re.S)
ADD_TO_PROMPT = ["Добавить в запрос", "Add to prompt"]
# Shown when an image is uploaded ("Права на использование этого изображения ... Отмена / Принимаю").
# The owner chose on 2026-12-03 that the adapter accepts it on the cluster's Flow accounts.
IMAGE_RIGHTS = ["Права на использование этого изображения", "Rights to use this image", "image usage rights"]
ACCEPT_RIGHTS = ["Принимаю", "I agree", "Agree", "Accept"]
NEW_PROJECT = ["Новый проект", "New project"]
# A "what's new" announcement over the page (2026-12-10: "Introducing Nano Banana 3!", a mat-dialog
# whose body is an iframe; outside it only "Посмотреть все журналы изменений" and "Начать"). It took
# the click meant for "Start generation": the prompt stayed in the composer and no clip started, on
# two accounts. Only a changelog is closed: it asks for no consent and grants nothing. A dialog with a
# checkbox or a radio (first-run consent, settings) is never touched here.
CHANGELOG_MARKERS = ["журналы изменений", "журнал изменений", "changelog", "release notes"]
# The home page got a composer and "quick flows" of its own (seen 2026-12-22): the project list and the
# "New project" button moved behind a "Projects" tab, and every clip failed with "no new-project button".
PROJECT_LINK_JS = "Array.from(document.querySelectorAll('a[href*=\"/project/\"]'))[0]"
NEW_PROJECT_JS = f"""(() => {{ const names = {json.dumps(NEW_PROJECT)};
    const b = Array.from(document.querySelectorAll('button, a, [role="button"]')).find(x => x.offsetWidth > 0 && !x.disabled
        && names.some(n => (x.innerText || '').trim().split('\\n').some(line => line.trim() === n)
            || (x.getAttribute('aria-label') || '').trim() === n));
    if (!b) return false; b.click(); return true; }})()"""
PROJECTS_TAB_JS = "Array.from(document.querySelectorAll('[role=\"tab\"]')).find(t => /grid_view/.test(t.innerText || ''))"
# Its guided tour ("1 / 3 Welcome to the new Flow homepage ... Next / Skip") covers the page. It asks for
# no consent; one with a checkbox or a radio is left alone, like the announcements below.
TOUR_SKIP = ["Skip", "Пропустить"]
CHANGELOG_CLOSE = ["Начать", "Get started", "Got it", "Понятно", "Закрыть", "Close"]
# The agent's own failure reply (measured on one account: "Something went wrong. Please try again.")
AGENT_ERROR = ["something went wrong", "что-то пошло не так", "произошла ошибка"]
# Why a clip was refused, as Flow words it under "Failed" (2026-12-26, a cartoon robot in a forest: "I can't
# generate the video you requested right now due to interests of third-party content providers. Please edit
# your prompt and try again."). Without such words ("Failed to generate the video", credits given back) the
# failure is Flow's own, and another account may draw the same description.
FAILED_WORDS = re.compile(r"\b(?:Failed|Ошибка)\s+(.{0,320})", re.S)
OTHERS_CONTENT = re.compile(r"third[- ]party|copyright|сторонн|правообладат|авторск", re.I)
REFUSED = re.compile(r"polic(?:y|ies)|guideline|violat|harmful|unsafe|prominent|(?:edit|change|modify) your prompt"
                     r"|политик|правил|наруш|(?:измените|отредактируйте) (?:запрос|описание)", re.I)
TRY_AGAIN = ["Try again", "Повторить попытку", "Повторить", "Попробовать ещё раз"]
BODY_JS = "document.body.innerText.toLowerCase()"
MAX_VIDEO_BYTES = 40 * 1024 * 1024
FLOW_HOME = "https://flow.google.com/"


class FlowError(RuntimeError):
    """A generation that did not produce a clip; `code` is safe to show to clients."""

    def __init__(self, code: str, message: str, until: float | None = None):
        super().__init__(message)
        self.code = code
        self.until = until      # when the account's credits refresh, if Flow said so


def refusal(words: str) -> Optional[str]:
    """The error code when Flow's failure text says the description itself was refused, else None."""
    said = " ".join(FAILED_WORDS.findall(words or ""))
    return "others_content" if OTHERS_CONTENT.search(said) else "content_refused" if REFUSED.search(said) else None


def new_clip(before: list[dict], now: list[dict]) -> bool:
    """Is the newest tile one that was not there `before`? Not by the count alone: the page draws only the
    tiles near the screen (16), so in a full project a new clip pushes the last one out and the count stays
    (2026-12-26: 6 and 6, a finished clip was reported as never started)."""
    if len(now) > len(before):
        return True
    was, are = [t.get("label") for t in before[:3]], [t.get("label") for t in now[:4]]
    return bool(was) and are[:len(was)] != was and len(are) > 1 and are[1:1 + len(was)] == was[:len(are) - 1]


def credit_refusals(body: str) -> list[float | None]:
    """Every "no credits" message in the page's lower-cased text, as the time the credits refresh (or None).
    The chat keeps old messages, so only one more than before the send belongs to this request."""
    found: list[float | None] = [None] * sum(body.count(n) for n in NO_CREDITS)
    for m in SHORT_OF_CREDITS.finditer(body):
        need, have, at = m.groups()
        if int(have) >= int(need):
            continue
        found.append(datetime.strptime(at, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp() if at else None)
    return found


def clip_seconds(data: bytes) -> Optional[int]:
    """A clip's real length from the mp4 movie header, rounded; None if it cannot be read."""
    at = data.find(b"mvhd")
    if at < 0 or len(data) < at + 36:
        return None
    if data[at + 4] == 1:       # version 1: 64-bit times
        scale, length = struct.unpack(">IQ", data[at + 24:at + 36])
    else:
        scale, length = struct.unpack(">II", data[at + 16:at + 24])
    return round(length / scale) or None if scale else None


class FlowAdapter(BaseAIAdapter):
    caps = Capabilities(chat=False, video_gen=True)

    def __init__(self):
        super().__init__("flow")

    # --- page helpers ------------------------------------------------------------------------------
    async def _js(self, ws, expr: str, timeout: float = 15.0, await_promise: bool = False):
        return await cdp.evaluate(ws, expr, timeout=timeout, await_promise=await_promise)

    async def _project_url(self, ws) -> Optional[str]:
        return await self._js(ws, """(() => {
            const m = location.pathname.match(/^\\/project\\/[0-9a-f-]{20,}/);
            return m ? location.origin + m[0] : null; })()""")

    DRAWN_JS = "!!document.body && document.body.innerText.trim().length > 20"

    async def ensure_project(self, ws, timeout: float = 25.0) -> str:
        """Lands on a project's main page (not a tile editor), creating one when on the home page."""
        url = await self._project_url(ws)
        here = await self._js(ws, "location.href")
        if url and here.rstrip("/") != url:
            await self.goto(ws, url)
        elif not url:
            if not (here or "").startswith("https://flow.google.com"):
                await self.goto(ws, FLOW_HOME)
            await self.wait_until(ws, "document.readyState === 'complete'", 15)
            # A tab left for days came up black, with nothing on it (2026-12-26): load it once more
            if not await self.wait_until(ws, self.DRAWN_JS, 6, interval=0.25):
                log.warning("flow: the home page is empty, loading it again")
                await self.goto(ws, FLOW_HOME)
                await asyncio.sleep(1.0)
                await self.wait_until(ws, "document.readyState === 'complete'", 15)
                await self.wait_until(ws, self.DRAWN_JS, 10, interval=0.25)
            if await self._js(ws, "location.pathname.startsWith('/age-restricted')"):
                raise FlowError("flow_unavailable", "Flow is not available for this account")
            await self.close_changelog(ws)
            await self.skip_tour(ws)
            await self._show_projects(ws)
            # Reuse the newest existing project (a fresh one after every restart would pile up)
            opened = await self._js(ws, f"(() => {{ const a = {PROJECT_LINK_JS}; if (a) {{ a.click(); return true; }} return false; }})()")
            # Pressed from inside the page: a mouse click is lost while the tab is in the background, so an
            # account without projects never got one (2026-12-23, two new accounts)
            if not opened and not await self.wait_until(ws, NEW_PROJECT_JS, 10, interval=0.25):
                raise FlowError("flow_unavailable", "Flow home page has no new-project button")
            await self.wait_until(ws, "/\\/project\\//.test(location.pathname)", 20)
            url = await self._project_url(ws)
        if not url:
            raise FlowError("flow_unavailable", "Flow did not open a project")
        if not await self.wait_until(ws, f"!!document.querySelector({json.dumps(COMPOSER)})", timeout):
            raise FlowError("flow_unavailable", "Flow composer did not appear")
        await self.close_changelog(ws)
        await self.skip_tour(ws)
        return url

    async def freshen(self, ws) -> None:
        """After a clip that could not start: from the home page back into a project with its composer.
        Raises FlowError when the page still offers no way to work."""
        await self.goto(ws, FLOW_HOME)
        await asyncio.sleep(1.5)
        await self.ensure_project(ws)

    async def _show_projects(self, ws) -> None:
        """Opens the home page's "Projects" tab; the older page shows its projects without one."""
        await self.wait_until(ws, f"!!({PROJECT_LINK_JS} || {PROJECTS_TAB_JS})", 10, interval=0.25)
        if await self._js(ws, f"""(() => {{ if ({PROJECT_LINK_JS}) return false;
                const t = {PROJECTS_TAB_JS}; if (!t) return false; t.click(); return true; }})()"""):
            # The list is loaded after the click; an account without projects only gets "New project"
            await self.wait_until(ws, f"!!{PROJECT_LINK_JS}", 6, interval=0.25)

    TOUR_JS = f"""(() => {{ const skip = {json.dumps(TOUR_SKIP)};
        const d = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]')).find(x => x.offsetWidth > 0
            && /^\\s*\\d+\\s*\\/\\s*\\d+/.test(x.innerText || '')
            && !x.querySelector('input[type="checkbox"], [role="checkbox"], input[type="radio"], [role="radio"]'));
        const b = d && Array.from(d.querySelectorAll('button')).find(x => skip.includes((x.innerText || '').trim()));
        if (!b) return false; b.click(); return true; }})()"""

    async def skip_tour(self, ws) -> bool:
        """Skips the guided tour of a new page (see TOUR_SKIP). True if one was open."""
        if not await self._js(ws, self.TOUR_JS):
            return False
        await asyncio.sleep(0.5)
        log.info("flow: skipped a guided tour")
        return True

    # {button: {x, y} | null} while a changelog announcement is open, null otherwise
    CHANGELOG_JS = f"""(() => {{ const marks = {json.dumps(CHANGELOG_MARKERS)}, close = {json.dumps(CHANGELOG_CLOSE)};
        const d = Array.from(document.querySelectorAll('mat-dialog-container, [role="dialog"], [aria-modal="true"]'))
          .find(x => x.offsetWidth > 0 && marks.some(m => (x.innerText || '').toLowerCase().includes(m))
            && !x.querySelector('input[type="checkbox"], [role="checkbox"], input[type="radio"], [role="radio"]'));
        if (!d) return null;
        const b = Array.from(d.querySelectorAll('button')).find(x => close.includes((x.innerText || '').trim()));
        if (!b) return {{button: null}};
        const r = b.getBoundingClientRect();
        return {{button: {{x: r.left + r.width / 2, y: r.top + r.height / 2}}}}; }})()"""

    async def close_changelog(self, ws, escape_only: bool = False) -> bool:
        """Closes a "what's new" announcement covering the page (see CHANGELOG_MARKERS).
        Escape first; then the dialog's own button, clicked like a user. True if one was closed.
        `escape_only`: leave one that Escape does not close (the click takes the browser's front)."""
        found = await self._js(ws, self.CHANGELOG_JS)
        if not found:
            return False
        await cdp.key(ws, "Escape", "Escape", 27)
        for _ in range(8):
            await asyncio.sleep(0.25)
            found = await self._js(ws, self.CHANGELOG_JS)
            if not found:
                break
        else:
            if escape_only:
                return False
            button = (found or {}).get("button") if isinstance(found, dict) else None
            if not button:
                raise FlowError("flow_unavailable", "A Flow announcement covers the page and has no close button")
            await self._to_front(ws)
            await cdp.click_at(ws, button["x"], button["y"])
            for _ in range(16):
                await asyncio.sleep(0.25)
                if not await self._js(ws, self.CHANGELOG_JS):
                    break
            else:
                raise FlowError("flow_unavailable", "A Flow announcement covers the page and would not close")
        log.info("flow: closed a what's-new announcement")
        return True

    async def check_session(self, ws, timeout: float = 5.0, recover: bool = True) -> tuple[bool, str]:
        try:
            val = await self._js(ws, """(() => ({
                host: location.host, path: location.pathname,
                composer: !!document.querySelector('[contenteditable="true"]'),
                signin: /accounts\\.google\\.com/.test(location.host),
                consent: Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'))
                    .some(d => d.offsetWidth > 0 && d.querySelector('input[type="checkbox"], [role="checkbox"]')
                        && /marketing|research|маркетинг|исследован/i.test(d.innerText))
            }))()""", timeout=timeout)
        except Exception as e:
            return False, f"probe_failed:{type(e).__name__}"
        if not isinstance(val, dict):
            return False, "probe_bad_result"
        if val.get("signin"):
            return False, "login"
        if val.get("host") != "flow.google.com":
            # A tab opened while the network was down keeps Chrome's error page
            # ("chromewebdata", DNS_PROBE_FINISHED_NO_INTERNET) forever: all six Flow
            # tabs sat on it for 20 h on 2026-11-30 and every video waited out the
            # queue. Going home again keeps the login cookies.
            if recover:
                log.warning("flow: tab is on %s, not Flow — reopening the Flow home page", val.get("host"))
                await self.goto(ws, FLOW_HOME)
                await self.wait_until(ws, "document.readyState === 'complete'", 15)
                return await self.check_session(ws, timeout=timeout, recover=False)
            return False, "page_error" if val.get("host") == "chromewebdata" else "wrong_page"
        path = str(val.get("path") or "")
        if path.startswith("/age-restricted"):
            return False, "flow_restricted"
        if path.startswith("/about"):
            # Signed in, but the account never went through Flow's first-run screens:
            # Flow sends it to the marketing page, which has no "New project" button.
            return False, "flow_not_onboarded"
        if val.get("consent"):
            # The first-run consent dialog ("Experience and shape AI tools…", marketing and research
            # opt-ins, "Next") sits over the home page and blocks every click. Two Flow tabs passed
            # this check while stuck on it (2026-12-02) and were offered clips that could not start.
            return False, "flow_not_onboarded"
        if await self.detect_challenge(ws):
            return False, "captcha"
        if recover:
            # A tour or an announcement counts as a dialog over the page, so the account gets no clips, and only
            # a clip used to close it: #1 stayed out from 2026-12-23 until this check closed it (2026-12-24).
            try:
                await self.skip_tour(ws)
                await self.close_changelog(ws, escape_only=True)
            except Exception as e:
                log.info("flow: a notice over the page stays: %s", type(e).__name__)
        # The home page and a tile editor have no composer; both are fine between jobs.
        return True, "ok"

    async def detect_challenge(self, ws):
        """Only a real reCAPTCHA challenge (the image-grid "bframe" popup) counts.

        Flow always shows the small reCAPTCHA badge (an `anchor` iframe); the base check
        matched it as `iframe[src*="captcha"]` and reported every Flow tab as captcha.
        """
        try:
            return await self._js(ws, """(() => { const f = Array.from(document.querySelectorAll('iframe[src*="recaptcha"][src*="bframe"]'))
                .find(e => e.offsetWidth > 50 && e.offsetHeight > 50); return f ? 'recaptcha-challenge' : null; })()""", timeout=8)
        except Exception:
            return None

    async def wait_for_input(self, ws, timeout: float = 10.0, *args, **kwargs) -> bool:
        return await self.wait_until(ws, "document.readyState === 'complete'", timeout)

    async def reset_chat(self, ws, timeout: float = 10.0) -> None:
        # There is no chat to clear; keep the tab on its project.
        try:
            await self.ensure_project(ws, timeout=timeout)
        except FlowError:
            pass

    async def is_fresh_chat(self, ws) -> bool:
        return True

    # Chat is never routed here (caps.chat is False); these exist to satisfy the interface.
    async def send_prompt(self, ws, prompt_text: str) -> bool:
        raise FlowError("unsupported", "Flow tabs do not take chat requests")

    async def read_response(self, ws, timeout: int = 45):
        return None

    # --- tiles ------------------------------------------------------------------------------------
    # An uploaded first frame gets a tile of its own, newest first. Counted, it passed for the new clip:
    # it has a picture and no percentage, so the picture was opened and "Download menu not found" (2026-12-22).
    CLIP_TILES_JS = ("Array.from(document.querySelectorAll('flow-grid-tile-container'))"
                     ".filter(t => !t.querySelector('flow-image-tile'))")
    TILES_JS = "(() => " + CLIP_TILES_JS + """.map(t => {
        const txt = (t.innerText || '');
        const pct = txt.match(/(\\d{1,3})\\s*%/);
        return { label: t.getAttribute('aria-label') || '', pct: pct ? +pct[1] : null,
                 thumb: !!t.querySelector('img[src*="/asb/"]'),
                 why: txt.slice(0, 600),
                 failed: /не удалось|failed|ошибка|error/i.test(txt) };
    }))()"""

    async def tiles(self, ws) -> list[dict]:
        return await self._js(ws, self.TILES_JS) or []

    APPROVALS_JS = """(() => {
        const want = %s;
        const els = Array.from(document.querySelectorAll('[role=radio], [role=option], [role=menuitemradio], button, label'));
        return els.filter(e => { const t = (e.innerText || '').replace(/^(check|close)\\s*/, '').trim();
                                 const r = e.getBoundingClientRect(); return want.includes(t) && r.width > 2; }).length;
    })()"""

    async def _approvals(self, ws) -> int:
        """How many "approve" choices the chat shows (old prompts keep theirs; only a new one may be clicked)."""
        return int(await self._js(ws, self.APPROVALS_JS % json.dumps(APPROVE)) or 0)

    async def _click_newest_approval(self, ws) -> bool:
        for texts in (APPROVE_ALWAYS, APPROVE):
            pos = await self._js(ws, """(() => {
                const want = %s;
                const els = Array.from(document.querySelectorAll('[role=radio], [role=option], [role=menuitemradio], button, label'))
                  .filter(e => { const t = (e.innerText || '').replace(/^(check|close)\\s*/, '').trim();
                                 const r = e.getBoundingClientRect(); return want.includes(t) && r.width > 2; });
                const el = els[els.length - 1]; if (!el) return null;
                el.scrollIntoView({block: 'center'}); const r = el.getBoundingClientRect();
                return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()""" % json.dumps(texts))
            if pos:
                await cdp.click_at(ws, pos["x"], pos["y"])
                return True
        return False

    async def _agent_errors(self, ws) -> int:
        """How many agent failure replies the chat shows (compared before/after a send)."""
        return int(await self._js(ws, f"""(() => {{ const t = document.body.innerText.toLowerCase();
            return {json.dumps(AGENT_ERROR)}.reduce((n, m) => n + t.split(m).length - 1, 0); }})()""") or 0)

    # --- image as the first frame ---------------------------------------------------------------
    async def _wait_event(self, ws, method: str, timeout: float) -> Optional[dict]:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, end - time.monotonic()))
            except (asyncio.TimeoutError, websockets.exceptions.WebSocketException):
                return None
            msg = json.loads(raw)
            if msg.get("method") == method:
                return msg.get("params") or {}
        return None

    # "open" / "closed" for the composer's media picker button, "clicked" after pressing it, null if absent
    PICKER_BUTTON_JS = """(() => { const press = %s;
        let box = document.querySelector('[contenteditable="true"]');
        for (let i = 0; box && i < 8; i++, box = box.parentElement) {
            const b = Array.from(box.querySelectorAll('button')).find(x =>
                /ингредиент|ingredient/i.test(x.getAttribute('aria-label') || '') || (x.innerText || '').trim() === 'add');
            if (!b) continue;
            const open = (b.innerText || '').trim() === 'close';
            if (press) { b.click(); return 'clicked'; }
            return open ? 'open' : 'closed';
        }
        return null; })()"""

    # Where to click to remove each removable ingredient chip in the composer (its "cancel" icon).
    # Only chips that carry that icon: the sent messages above show the same pictures without it.
    LEFTOVER_INGREDIENTS_JS = """(() => {
        let box = document.querySelector('[contenteditable="true"]');
        for (let i = 0; box && i < 8; i++, box = box.parentElement) {
            const spots = Array.from(box.querySelectorAll('button'))
              .filter(b => /^(ингредиент|ingredient)$/i.test((b.getAttribute('aria-label') || '').trim()))
              .map(b => Array.from(b.querySelectorAll('mat-icon, i, span')).find(x => (x.innerText || '').trim() === 'cancel'))
              .filter(Boolean)
              .map(x => { const r = x.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; });
            if (spots.length) return spots;
        }
        return []; })()"""

    async def drop_leftover_ingredients(self, ws) -> int:
        """Removes ingredients left in the composer by an earlier request whose prompt was not sent.

        clear_composer_text empties the text only. 2026-12-10: a clip's ingredient stayed in the
        composer after its prompt was not taken, and the next request (another client's) went out
        with it. A chip that will not go rests the tab rather than leak into the next clip.
        """
        dropped = 0
        for _ in range(6):
            spots = await self._js(ws, self.LEFTOVER_INGREDIENTS_JS) or []
            if not spots:
                if dropped:
                    log.info("flow: removed %d ingredient(s) left over from an earlier request", dropped)
                return dropped
            await self._to_front(ws)
            await cdp.click_at(ws, spots[0]["x"], spots[0]["y"])
            dropped += 1
            await asyncio.sleep(0.5)
        raise FlowError("flow_unavailable", "Flow keeps an ingredient from an earlier request in the composer")

    async def close_picker(self, ws) -> None:
        """Closes a media picker left open by an earlier, interrupted request."""
        if await self._js(ws, self.PICKER_BUTTON_JS % "false") == "open":
            await self._js(ws, self.PICKER_BUTTON_JS % "true")
            await asyncio.sleep(0.5)

    async def attach_image(self, ws, path: str, timeout: float = 45.0) -> None:
        """Uploads `path` through the composer's media picker and adds it to the prompt."""
        # The composer's "+" is an icon button whose text is the ligature "add" ("close" while the
        # picker is open) and whose label is "Добавить ингредиенты..." / "Add ingredients...". The
        # page header has another "add", so look in the composer's own container, walking up from it.
        state = await self._js(ws, self.PICKER_BUTTON_JS % "false")
        if state == "closed":
            state = await self._js(ws, self.PICKER_BUTTON_JS % "true")
        if state not in ("clicked", "open"):
            raise FlowError("image_upload_failed", "Flow attach button not found")
        if not await self.wait_until(ws, "document.body.innerText.includes('Загрузить') || document.body.innerText.includes('Upload')", 8):
            raise FlowError("image_upload_failed", "Flow media picker did not open")
        await cdp.call(ws, "Page.enable")
        try:
            await cdp.call(ws, "Page.setInterceptFileChooserDialog", {"enabled": True})
            spot = await self._js(ws, self.UPLOAD_BUTTON_JS)      # by its icon: the label changes
            if spot:
                await cdp.click_at(ws, spot["x"], spot["y"])
            else:
                await cdp.click_text(ws, UPLOAD, timeout=5)
            ev = await self._wait_event(ws, "Page.fileChooserOpened", 8)
            if not ev or not ev.get("backendNodeId"):
                raise FlowError("image_upload_failed", "Flow did not open a file chooser")
            await cdp.call(ws, "DOM.setFileInputFiles", {"files": [path], "backendNodeId": ev["backendNodeId"]})
        finally:
            try:
                await cdp.call(ws, "Page.setInterceptFileChooserDialog", {"enabled": False})
                await cdp.call(ws, "Page.disable")
            except Exception:
                pass
        # The picker lists every asset of the project and keeps an older one selected while the upload
        # runs; "Add to prompt" takes the selected one. Pressed too early it added the previous clip,
        # someone else's, to the request (2026-12-22). So: this file's own row, uploaded and selected.
        row = self.UPLOADED_ROW_JS % json.dumps(os.path.basename(path))
        await self._accept_image_rights(ws, wait=1.5)
        if not await self.wait_until(ws, f"({row} || {{}}).ready", timeout, interval=0.25):
            raise FlowError("image_upload_failed", "Flow did not finish the upload")
        for _ in range(3):
            spot = await self._js(ws, row) or {}
            if spot.get("selected"):
                break
            if spot:
                await cdp.click_at(ws, spot["x"], spot["y"])
            await self.wait_until(ws, f"({row} || {{}}).selected", 3, interval=0.25)
        else:
            raise FlowError("image_upload_failed", "Flow did not select the uploaded image")
        if not await cdp.click_text(ws, ADD_TO_PROMPT, timeout=10):
            raise FlowError("image_upload_failed", "Flow did not accept the image")
        await self._accept_image_rights(ws, wait=4.0)
        await asyncio.sleep(1.0)
        chips = await self._js(ws, self.INGREDIENTS_JS) or []
        if len(chips) != 1 or "videocam" in chips[0]:
            raise FlowError("image_upload_failed", f"The composer holds {chips} instead of the uploaded image")

    UPLOAD_BUTTON_JS = """(() => {
        const b = Array.from(document.querySelectorAll('.cdk-overlay-container button')).find(x => x.offsetWidth > 0
            && Array.from(x.querySelectorAll('mat-icon')).some(i => (i.innerText || '').trim() === 'upload'));
        if (!b) return null; const r = b.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()"""

    # The picker's row of one file, by its exact name: where to click, uploaded or not, selected or not
    UPLOADED_ROW_JS = """(() => { const name = %s;
        const o = Array.from(document.querySelectorAll('[role="option"]'))
          .find(x => ((x.querySelector('.asset-title') || x).innerText || '').trim().split('\\n')[0] === name);
        if (!o) return null;
        // While it uploads the row shows a spinner; then its picture, or the plain "image" icon
        const i = o.querySelector('img'), r = o.getBoundingClientRect(), icon = o.querySelector('mat-icon');
        return { x: r.left + r.width / 2, y: r.top + r.height / 2,
                 ready: !o.querySelector('[role="progressbar"], mat-spinner')
                   && (i ? i.complete && i.naturalWidth > 0 : !!icon && (icon.innerText || '').trim() === 'image'),
                 selected: o.getAttribute('aria-selected') === 'true' || /(^|[\\s-])(selected|active)\\b/.test(o.className) }; })()"""

    # What the composer holds besides the text: each ingredient chip's icons ("cancel videocam" for a clip)
    INGREDIENTS_JS = """(() => {
        let box = document.querySelector('[contenteditable="true"]');
        for (let i = 0; box && i < 8; i++, box = box.parentElement) {
            const chips = Array.from(box.querySelectorAll('button'))
              .filter(b => /^(ингредиент|ingredient)$/i.test((b.getAttribute('aria-label') || '').trim()));
            if (chips.length) return chips.map(b => (b.innerText || '').replace(/\\s+/g, ' ').trim());
        }
        return []; })()"""

    async def _accept_image_rights(self, ws, wait: float) -> bool:
        """Accepts the image-rights dialog when Flow shows it (owner's call 2026-12-03).
        Left open, it sits over the composer and the prompt is never sent."""
        shown = f"{json.dumps(IMAGE_RIGHTS)}.some(t => document.body.innerText.toLowerCase().includes(t.toLowerCase()))"
        if not await self.wait_until(ws, shown, wait, interval=0.25):
            return False
        if not await cdp.click_text(ws, ACCEPT_RIGHTS, timeout=5):
            raise FlowError("image_upload_failed", "Flow image-rights dialog has no accept button")
        await self.wait_until(ws, f"!({shown})", 5, interval=0.25)
        log.info("flow: accepted the image-rights dialog")
        return True

    # --- generation ----------------------------------------------------------------------------
    SEND_POS_JS = """(() => {
        const b = Array.from(document.querySelectorAll('button')).reverse()
          .find(x => /arrow_forward/.test(x.innerText || '') && !x.disabled && x.getAttribute('aria-disabled') !== 'true');
        if (!b) return null; const r = b.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()"""
    COMPOSER_TEXT_JS = f"((document.querySelector({json.dumps(COMPOSER)}) || {{}}).innerText || '').trim().length"

    async def _send(self, ws, text: str) -> None:
        """Types the prompt into a cleared composer and presses "Start generation".

        Measured: the button is still disabled for a moment after the text lands, and
        Enter does not send in Flow — so wait for it to enable, click it, and confirm
        the composer emptied (a real mouse click as a fallback).
        """
        # Measured: in a background tab (the Gemini tab of the same browser in front) the prompt is
        # typed but "Start generation" ignores the click. Bring the Flow tab to the front first.
        await self._to_front(ws)
        ok = await self._js(ws, f"""(() => {{ const c = document.querySelector({json.dumps(COMPOSER)});
            if (!c) return false; c.focus(); return true; }})()""")
        if not ok:
            raise FlowError("flow_unavailable", "Flow composer not found")
        await self.clear_composer_text(ws, COMPOSER)
        await cdp.insert_text(ws, text)
        pos = None
        end = time.monotonic() + 8
        while time.monotonic() < end and not pos:
            pos = await self._js(ws, self.SEND_POS_JS)
            if not pos:
                await asyncio.sleep(0.25)
        if not pos:
            raise FlowError("generation_not_started", "Flow send button stayed disabled")
        # 2026-12-02: a script click (element.click()) followed by a mouse click left the prompt in
        # place, while a real mouse click on the visible tab started the clip at once. So: make sure
        # the tab is in front, click like a user, and keep the script click as the fallback.
        await self._to_front(ws)
        await cdp.click_at(ws, pos["x"], pos["y"])
        if await self.wait_until(ws, f"!({self.COMPOSER_TEXT_JS})", 5):
            return
        # An announcement that opened after the project loaded takes the click: close it, click again
        if await self.close_changelog(ws):
            pos = await self._js(ws, self.SEND_POS_JS) or pos
            await self._to_front(ws)
            await cdp.click_at(ws, pos["x"], pos["y"])
            if await self.wait_until(ws, f"!({self.COMPOSER_TEXT_JS})", 5):
                return
        await self._to_front(ws)
        await self._js(ws, """(() => { const b = Array.from(document.querySelectorAll('button')).reverse()
            .find(x => /arrow_forward/.test(x.innerText || '') && !x.disabled); if (b) b.click(); return !!b; })()""")
        if not await self.wait_until(ws, f"!({self.COMPOSER_TEXT_JS})", 6):
            vis = await self._js(ws, "document.visibilityState")
            raise FlowError("generation_not_started", f"Flow did not take the prompt (tab {vis})")

    async def _to_front(self, ws, timeout: float = 5.0) -> bool:
        """Brings the Flow tab to the front and waits until the page reports itself visible."""
        try:
            await cdp.call(ws, "Page.bringToFront", timeout=5)
        except Exception:
            pass
        return await self.wait_until(ws, "document.visibilityState === 'visible'", timeout, interval=0.25)

    async def generate_video(self, ws, prompt: str, *, image_path: Optional[str] = None,
                             model_label: str = "Veo 3.1 Lite", seconds: int = 8, aspect: str = "16:9",
                             timeout: float = 300.0, after_start=None) -> tuple[bytes, dict]:
        """One clip for `prompt` (optionally starting from `image_path`). Returns (mp4 bytes, meta)."""
        t0 = time.monotonic()
        await self.ensure_project(ws)
        await self.drop_leftover_ingredients(ws)
        before = await self.tiles(ws)
        for _ in range(8):      # a project just opened draws its clips a moment later: they are not new ones
            if before:
                break
            await asyncio.sleep(0.5)
            before = await self.tiles(ws)
        # Counted BEFORE sending: an approval or error left over from an earlier prompt must never be acted on
        errors_before = await self._agent_errors(ws)
        approvals_before = await self._approvals(ws)
        refusals_before = len(credit_refusals(await self._js(ws, BODY_JS) or ""))
        if not image_path:
            await self.close_picker(ws)
        if image_path:
            # 2026-12-02: "Flow did not open a file chooser" came from a background tab, like the send
            await self._to_front(ws)
            await self.attach_image(ws, image_path)
        # Explicit and short: the agent otherwise brainstorms variations (slower, more credits)
        # The length is said too: without it Omni makes 4 s (measured 2026-12-22)
        text = (f"Generate exactly 1 video with {model_label}, {seconds} seconds long, aspect ratio {aspect}. "
                f"Do not ask questions and do not make variations. "
                + ("Use the attached image as the first frame. " if image_path else "")
                + f"Video description: {prompt}")
        try:
            await self._send(ws, text)
        except FlowError as e:
            # A page open for days types the prompt and ignores its send button (2026-12-26). The prompt is still
            # in the composer, so nothing was started: one fresh page, then once more. Not with an image: it is
            # lost with the page, and the next account takes the clip.
            if e.code != "generation_not_started" or image_path or not await self._fresh_page(ws, before):
                raise
            before = await self.tiles(ws)
            errors_before = await self._agent_errors(ws)
            approvals_before = await self._approvals(ws)
            refusals_before = len(credit_refusals(await self._js(ws, BODY_JS) or ""))
            await self._send(ws, text)
        # Approval (skipped once "always approve" was chosen in the project) or a new rendering tile
        approved = False
        retried = False
        end = time.monotonic() + 120
        while time.monotonic() < end:
            refusals = credit_refusals(await self._js(ws, BODY_JS) or "")
            if len(refusals) > refusals_before:
                raise FlowError("quota_exceeded", f"Not enough Flow credits on this account for {model_label}",
                                until=max((u for u in refusals if u), default=None))
            if await self._agent_errors(ws) > errors_before:
                if retried or not await cdp.click_text(ws, TRY_AGAIN, timeout=3):
                    raise FlowError("account_error", "Flow agent answered with an error on this account")
                retried = True
                errors_before += 1
                end = time.monotonic() + 120
            if new_clip(before, await self.tiles(ws)):
                break
            if not approved and await self._approvals(ws) > approvals_before:
                approved = await self._click_newest_approval(ws)
            await asyncio.sleep(1.0)
        else:
            raise FlowError("generation_not_started", "Flow did not start a generation")
        if after_start:
            # Rendering happens on Google's side: the chat tab of this browser may have the front back
            try:
                await after_start()
            except Exception:
                pass
        # Wait for the newest tile to finish rendering
        while time.monotonic() - t0 < timeout:
            now = await self.tiles(ws)
            top = now[0] if now else {}
            if top.get("failed"):
                raise FlowError(await self._why_failed(ws, text, top), "Flow reported a failed generation")
            if top.get("thumb") and top.get("pct") is None:
                break
            await asyncio.sleep(2.0)
        else:
            raise FlowError("timeout", "The clip was not ready in time")
        data = await self._download_newest(ws)
        return data, {"label": top.get("label"), "seconds": clip_seconds(data) or seconds,
                      "elapsed": round(time.monotonic() - t0, 1)}

    async def _fresh_page(self, ws, before: list[dict]) -> bool:
        """Loads the project again; False when it does not come back as it was (a clip may have started)."""
        url = await self._project_url(ws)
        if not url:
            return False
        log.warning("flow: the prompt was not taken, loading the project again")
        await self.goto(ws, url)
        await asyncio.sleep(1.5)
        await self.ensure_project(ws)
        end = time.monotonic() + 12
        while time.monotonic() < end:
            now = await self.tiles(ws)
            if len(now) >= len(before):
                return [t.get("label") for t in now] == [t.get("label") for t in before]
            await asyncio.sleep(0.5)
        return False

    async def _why_failed(self, ws, sent: str, tile: dict) -> str:
        """The error code of a failed clip: refused for its description, or simply not made."""
        tail = " ".join(sent.split())[-60:]
        for wait in (0.0, 2.5):         # the chat explains a moment after the tile turns red
            await asyncio.sleep(wait)
            page = " ".join((await self._js(ws, "document.body.innerText") or "").split())
            at = page.rfind(tail)
            code = refusal(str(tile.get("why") or "")) or (refusal(page[at + len(tail):]) if at >= 0 else None)
            if code:
                return code
        return "generation_failed"

    async def _download_newest(self, ws) -> bytes:
        """The newest tile's mp4.

        Fast path: the first time a clip is opened, the editor fetches it from a signed
        `flow-content.google/video/...` URL that shows up in the page's resource timings,
        so it can be re-read inside the page. Later opens are served from the player's own
        cache (a worker), which the page cannot see; then the clip is saved the way a user
        would: download menu -> "720p" with Chrome's download folder pointed at a temporary
        directory of ours (same container as Chrome).
        """
        try:
            await cdp.call(ws, "Page.bringToFront", timeout=5)
        except Exception:
            pass
        await self._js(ws, "performance.clearResourceTimings(); 1")
        opened = await self._js(ws, "(() => { const t = " + self.CLIP_TILES_JS + """[0];
            const target = t && (t.querySelector('img') || t); if (!target) return false;
            target.click(); return true; })()""")
        if not opened or not await self.wait_until(ws, "/\\/edit\\//.test(location.pathname)", 15):
            raise FlowError("download_failed", "No result tile to open")
        data = None
        if await self.wait_until(ws, "performance.getEntriesByType('resource')"
                                     ".some(e => e.name.includes('flow-content.google/video/'))", 15, interval=0.5):
            url = await self._js(ws, "performance.getEntriesByType('resource').map(e => e.name)"
                                     ".filter(n => n.includes('flow-content.google/video/')).pop()")
            got = await cdp.fetch_as_base64(ws, url, timeout=90, max_bytes=MAX_VIDEO_BYTES)
            if got:
                data = base64.b64decode(got[1])
        if data is None:
            data = await self._save_via_menu(ws)
        try:
            await self.ensure_project(ws)        # leave the editor for the next job
        except FlowError:
            pass
        if data[4:8] != b"ftyp":
            raise FlowError("download_failed", "Unexpected clip format")
        return data

    async def _save_via_menu(self, ws, timeout: float = 90.0) -> bytes:
        folder = tempfile.mkdtemp(prefix="flow-dl-", dir=cfg.ATTACHMENT_DIR or None)
        try:
            await cdp.call(ws, "Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": folder})
            clicked = await self._js(ws, """(() => {
                const b = Array.from(document.querySelectorAll('button'))
                  .find(x => (x.innerText || '').trim() === 'download' && x.getBoundingClientRect().top < 120);
                if (b) { b.click(); return true; } return false; })()""")
            if not clicked or not await cdp.click_text(ws, ["720p"], timeout=10):
                raise FlowError("download_failed", "Download menu not found")
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                done = [f for f in os.listdir(folder) if not f.endswith(".crdownload")]
                if done:
                    path = os.path.join(folder, done[0])
                    with open(path, "rb") as f:
                        return f.read()
                await asyncio.sleep(0.5)
            raise FlowError("download_failed", "The download did not finish")
        finally:
            try:
                await cdp.call(ws, "Page.setDownloadBehavior", {"behavior": "default"})
            except Exception:
                pass
            shutil.rmtree(folder, ignore_errors=True)
