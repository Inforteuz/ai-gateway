import asyncio
import json
import time
import re
from typing import Optional

from .. import cdp, logs
from .. import settings as cfg
from .base_adapter import READ_TEXT_JS, BaseAIAdapter, Capabilities

# gemini.google.com (measured on the live page):
#   input    : rich-textarea div.ql-editor[contenteditable] (aria "Enter a prompt for Gemini")
#   send     : button[aria-label="Send message"] (.send-button)
#   stop     : the aria-label "Stop ..." button — present while the answer is being written
#   answer   : message-content .markdown inside the last <model-response>
#   new chat : navigate to /app; after the first answer the URL becomes /app/<id>
# Also works logged out (Gemini 3.5 Flash); "17*23" answered "391" in ~4 s.
# Logged in (account UI in Russian): the "Авто" (Gemini 3) model is available,
# "3.1 Pro" and "4 Argon" are locked. There is a "Временный чат" (temporary chat) button —
# a temporary chat does not appear in "recent chats" and is deleted after 72 hours; so every
# request runs in that mode and the owner's chats are never touched.

log = logs.get("gemini")

GEMINI_HOME = "https://gemini.google.com/app"
# MEASURED 2026-12-24 (#3): Google is moving accounts to a second page layout (React). The old
# elements are gone there: the editor is Lexical (no `.ql-editor`, no Quill object), and questions
# and answers are `section[data-test-id]` instead of `user-query` / `model-response`. The adapter
# found no input field on it, so every request on that account failed after ~15 s. Each selector
# below therefore names both layouts.
GEMINI_INPUT = ('rich-textarea div.ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], '
                '[data-test-id="prompt-input"][contenteditable="true"]')
GEMINI_SEND = ('button.send-button, button[data-test-id="send-button"], button[aria-label="Send message"], '
               'button[aria-label*="Отправить" i]')
GEMINI_ANSWER = 'model-response, [data-test-id="model-response"]'
GEMINI_QUESTION = 'user-query, [data-test-id="user-query"]'
# In the new layout one answer block also holds the action bar and a header above each code block
# ("Python", copy, download); they are hidden while the text is read (see read_response).
# The account UI may be in Russian — button labels are matched in both languages
_STOP_RE = "/stop|останов/i"
_TEMP_RE = "/temporary chat|временный чат/i"
# Centre of the "Временный чат" (temporary chat) button (null if not visible)
_TEMP_BUTTON_JS = f"""(() => {{
    const b = [...document.querySelectorAll('button')].filter(e => e.offsetParent)
        .find(b => {_TEMP_RE}.test(b.getAttribute('aria-label') || ''));
    if (!b) return null; const r = b.getBoundingClientRect();
    return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
}})()"""
# Logged-out marker: a visible "Войти" / "Sign in" button or link
_LOGGED_OUT_JS = """(() => [...document.querySelectorAll('a, button')].filter(e => e.offsetParent)
    .some(e => /^(войти|sign in)$/i.test((e.innerText || e.getAttribute('aria-label') || '').trim())))()"""
# Temporary mode marker. MEASURED: the `is-temporary-chat` class is added to `chat-window`
# within ~250 ms of the click (together with the banner) — the primary marker.
# Fallback: the explanatory text on the page (ru/en). NOTE: "Временные чаты" is a link: it is
# followed by a line break and the invisible text "Откроется в новом окне" (opens in a new window).
_TEMP_STATE_JS = """(() => {
    if (document.querySelector('chat-window.is-temporary-chat, [data-test-id="temporary-chat-zero-state"], '
        + '[data-test-id="temporary-chat-header"]')) return true;
    const t = (document.body.innerText || '').replace(/\\s+/g, ' ');
    // The link carries invisible "Откроется в новом окне" text — allow a short gap in between
    return /Временные чаты.{0,60}не появляются|Temporary chats.{0,60}(won.t|don.t|aren.t|are not|do not)/i.test(t);
})()"""


class GeminiAdapter(BaseAIAdapter):
    IMAGE_DONE_RELIABLE = True
    # The input field truncates everything beyond 32 000 characters (MEASURED) — the pool
    # fits long requests to this limit with compose.fit_prompt.
    MAX_INPUT_CHARS = 31000
    FILE_INPUT = 'input[type="file"]'
    # MEASURED: the `input[type=file]` elements only exist in the DOM while the
    # "Загрузка и инструменты" (➕, upload and tools) menu is open, whereas a `paste` into
    # the composer uploads the file at once (`uploader-file-preview` + blob <img>). Hence paste first.
    UPLOAD_METHODS = ("paste", "drop", "input")
    # Remove-attachment button: aria-label "закрыть прикрепленный файл" (close attached file)
    ATTACHMENT_REMOVE = (BaseAIAdapter.ATTACHMENT_REMOVE
                         + ', button[aria-label*="закрыть прикрепленный" i], .gem-attachment-close-button button')

    # Capabilities measured live (production, temporary chat, staging adapter):
    #   vision    — image (paste) + question: ~2 s upload, correct answer;
    #   files     — txt/pdf (paste), a random code from the file came back verbatim;
    #   image_gen — draws EVEN in a temporary chat (unlike ChatGPT), ~12-13 s,
    #               1024 px PNG; editing (sent image + instruction) works the same way.
    # `delete_chats=True` — the owner allowed deleting all chats on this account
    # (see `delete_old_chats`).
    #   tool_calling — via the cluster's text tool protocol (cluster/tools.py); since it
    #               serves as the main model, agent CLIs (with tools) depend on
    #               it. Measured in a live test.
    caps = Capabilities(tool_calling=True, vision=True, files=True, image_gen=True, image_edit=True, delete_chats=True)

    def __init__(self):
        super().__init__("gemini")

    # These are Gemini's decorative new-chat background layers, not answer or
    # progress animations. Animating their large blurred gradients continuously
    # saturated software rendering on the production host, including when idle.
    _QUIET_BACKGROUND_JS = """(() => {
        if (!document.head) return false;
        if (document.getElementById('sf-quiet-background')) return true;
        const style = document.createElement('style');
        style.id = 'sf-quiet-background';
        style.textContent = '.nl-blob,.gradient-strip{animation:none!important;}';
        document.head.appendChild(style);
        return true;
    })()"""

    async def prepare_page(self, ws) -> bool:
        """Make decorative backgrounds static without changing chat contents."""
        try:
            return bool(await cdp.evaluate(ws, self._QUIET_BACKGROUND_JS, timeout=5))
        except Exception as exc:
            # A navigating page can reject the evaluation; input readiness and
            # the next probe retry it. This is not a session/authentication error.
            log.debug("gemini: background preparation deferred: %s", type(exc).__name__)
            return False

    async def wait_for_input(self, ws, timeout: float = 10.0,
                             selector: str = GEMINI_INPUT) -> bool:
        await self.prepare_page(ws)
        ready = await super().wait_for_input(ws, timeout=timeout, selector=selector)
        if ready:
            # Navigation may have replaced the document during the wait.
            await self.prepare_page(ws)
        return ready

    async def check_session(self, ws, timeout: float = 5.0,
                            recover: bool = True) -> tuple[bool, str]:
        await self.prepare_page(ws)
        return await super().check_session(ws, timeout=timeout, recover=recover)

    # --- Mode picker ----------------------------------------------------------------
    #
    # MEASURED on two live accounts. The chip next to the composer is found by class,
    # never by its label: that is translated ("Pro" on an English account, "Gemini Авто"
    # on a Russian one). The chip shows a SHORT name while the menu shows the full one,
    # so the two are compared with `_chip_is`, not for equality.
    #
    # Menu items are `[role=menuitem]`, first line the model name, second its (translated)
    # description, e.g. "3.6 Flash | All-around help" and "3.1 Pro | Расширенные
    # возможности рассуждения". The current one carries the class `selected`. The last
    # item ("Thinking level") is a submenu, not a model - matching the first line exactly
    # keeps it out. An account with no paid plan is offered fewer models.
    _CHIP = 'button[class*="input-area-swit"]'
    _CUR_MODEL_JS = ("((document.querySelector('button[class*=\"input-area-swit\"]') || {}).innerText || '')"
                     ".replace(/\\s+/g, ' ').trim()")
    _TRIGGER_JS = """(() => { const b = document.querySelector('button[class*="input-area-swit"]');
        if (!b) return null; const r = b.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()"""
    _ITEM_JS = """(name => { const want = name.trim().toLowerCase();
        for (const el of document.querySelectorAll('[role="menuitem"]')) {
            const first = (el.innerText || '').split('\\n')[0].trim().toLowerCase();
            if (first !== want) continue;
            const r = el.getBoundingClientRect();
            if (!r.width || !r.height) continue;
            return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        }
        return null; })"""

    @staticmethod
    def _chip_is(chip: str, target: str) -> bool:
        """Does the chip's short name stand for `target`?

        "Pro" stands for "3.1 Pro", "Flash" for "3.6 Flash". "Gemini Авто" (an account
        without a plan) stands for none of them, so the menu gets opened and the model
        is chosen properly.
        """
        short = re.sub(r"^gemini\b", "", chip.strip(), flags=re.I).strip().lower()
        return bool(short) and target.strip().lower().endswith(short)

    def has_variant(self, variant: str) -> bool:
        return variant == "fallback" and bool(cfg.GEMINI_FALLBACK_MODEL) \
            and cfg.GEMINI_FALLBACK_MODEL != cfg.GEMINI_MODEL

    async def select_variant(self, ws, variant: Optional[str]) -> Optional[str]:
        """Picks the requested Gemini model, checking it on EVERY request.

        The choice sticks to the account, so a model left over from an earlier request
        would silently answer the next one. If the account cannot offer the requested
        model — an error, and the balancer sends the request to another instance; there
        is no silent switch to whatever happens to be selected.
        """
        target = {None: cfg.GEMINI_MODEL, "fallback": cfg.GEMINI_FALLBACK_MODEL}.get(variant, variant)
        if not target:
            return None
        cur = await cdp.evaluate(ws, self._CUR_MODEL_JS, timeout=10) or ""
        if self._chip_is(cur, target):
            return target
        # The menu animates open: an item read while it is still moving is clicked in the
        # wrong place. So it is clicked only once two reads agree on the position.
        for _ in range(2):
            pos = await cdp.evaluate(ws, self._TRIGGER_JS, timeout=10)
            if not isinstance(pos, dict):
                break
            await cdp.click_at(ws, pos["x"], pos["y"])
            prev = None
            for _ in range(15):
                await asyncio.sleep(0.25)
                item = await cdp.evaluate(ws, f"({self._ITEM_JS})({json.dumps(target)})", timeout=10)
                if isinstance(item, dict) and item == prev:
                    await cdp.click_at(ws, item["x"], item["y"])
                    break
                prev = item if isinstance(item, dict) else None
            for _ in range(12):
                await asyncio.sleep(0.25)
                cur = await cdp.evaluate(ws, self._CUR_MODEL_JS, timeout=10) or ""
                if self._chip_is(cur, target):
                    log.info("gemini: model selected — %s", target)
                    return target
            await cdp.key(ws, "Escape", "Escape", 27)
            await asyncio.sleep(0.3)
        raise RuntimeError(f"gemini: '{target}' modeli tanlanmadi (hozirgisi: {cur or '?'})")

    # How long to wait for the "Временный чат" button on a cold load (seconds)
    TEMP_BUTTON_WAIT = 8.0
    # ... and on a page that was already open, before it is loaded afresh
    TEMP_BUTTON_WAIT_STALE = 3.0

    async def _temp_button(self, ws, wait: float) -> Optional[dict]:
        """Centre of the temporary chat button once it shows; None after `wait` s or when logged out."""
        for _ in range(int(wait / 0.5)):
            pos = await cdp.evaluate(ws, _TEMP_BUTTON_JS, timeout=5)
            if isinstance(pos, dict):
                return pos
            if await cdp.evaluate(ws, _LOGGED_OUT_JS, timeout=5):
                return None
            await asyncio.sleep(0.5)
        return None

    async def reset_chat(self, ws, timeout: float = 12.0) -> None:
        """Every request runs in a new TEMPORARY chat.

        Navigating to /app opens a regular chat — temporary mode is re-enabled with the
        button every time (it does not survive navigation). Logged out there is no button:
        then a plain new chat is used (history is not saved anyway).
        """
        # SPEED: if the conversation has a "Новый чат" (new chat) button, open it within the SPA
        # (a full load took 3-4 s and grew renderer memory); otherwise navigate to /app.
        spa = await cdp.evaluate(ws, """(() => {
            const b = [...document.querySelectorAll('button, a')].filter(e => e.offsetParent)
                .find(e => /^(новый чат|new chat)$/i.test((e.getAttribute('aria-label') || '').trim()));
            if (!b) return false; b.click(); return true;
        })()""", timeout=5)
        if spa:
            await asyncio.sleep(0.8)
            if not await cdp.evaluate(ws, """(() => document.querySelectorAll(%s).length === 0
                    && /^\\/app\\/?$/.test(location.pathname))()""" % json.dumps(GEMINI_ANSWER), timeout=5):
                spa = False
        if not spa:
            await self.goto(ws, GEMINI_HOME)
        await self.wait_for_input(ws, timeout=timeout, selector=GEMINI_INPUT)
        if await cdp.evaluate(ws, _TEMP_STATE_JS, timeout=5):
            return
        # MEASURED: after the click the explanatory text appears with a delay —
        # previously the button was clicked a second time and the mode got switched OFF
        # again. Now it is clicked once (with a real mouse) and the state is awaited for 3 s.
        # MEASURED: on a cold load after a Chrome restart the input field is there, but the
        # "Временный чат" button appears a few seconds LATER. Previously a button not found
        # right away was treated as logged-out mode and the first request after a restart ran
        # in a regular chat and landed in history. Now the button is awaited.
        # MEASURED: in a narrow window a side panel (drawer) left open covers the page —
        # a real mouse click hits its backdrop instead of the button and the mode never
        # turns on. So the panel is closed first.
        if await cdp.evaluate(ws, self._DRAWER_OPEN_JS, timeout=5):
            await cdp.evaluate(ws, self._CLOSE_PANEL_JS, timeout=5)
            await asyncio.sleep(0.8)
        pos = await self._temp_button(ws, self.TEMP_BUTTON_WAIT_STALE)
        if pos is None and not await cdp.evaluate(ws, _LOGGED_OUT_JS, timeout=5):
            # MEASURED 2026-12-24 (#2, #11, #17): a page left open for hours loses the button for
            # good (its side panel shows an endless spinner); every request then waited 8 s and ran
            # in a regular chat. After one full load the button is there within 2.4 s.
            log.info("gemini: no temporary chat button on this page — loading it afresh")
            await self.goto(ws, GEMINI_HOME)
            await self.wait_for_input(ws, timeout=timeout, selector=GEMINI_INPUT)
            pos = await self._temp_button(ws, self.TEMP_BUTTON_WAIT)
        if pos is None:
            if not await cdp.evaluate(ws, _LOGGED_OUT_JS, timeout=5):
                log.warning("gemini: 'Временный чат' button not found — the request goes to a regular chat")
            return   # logged out: no button, history is not saved anyway
        await cdp.click_at(ws, pos["x"], pos["y"])
        for _ in range(20):
            await asyncio.sleep(0.25)
            if await cdp.evaluate(ws, _TEMP_STATE_JS, timeout=5):
                # Enabling the mode re-renders the input field — wait for the new one,
                # otherwise the text would land in the old (hidden) field and never be sent.
                await asyncio.sleep(0.5)
                await self.wait_for_input(ws, timeout=timeout, selector=GEMINI_INPUT)
                return
        log.warning("gemini: temporary chat did not turn on — the request goes to a regular chat")

    # Reasoning level (logged in, the "Уровень рассуждений" menu; measured):
    # Низкая (default) / Средний / Высокая. In the English UI: Low / Medium / High.
    EFFORT_LABELS = {
        # Gemini updated its Russian menu to grammatically masculine labels:
        # "Низкий / Средний / Высокий". Older pages used feminine forms.
        "none": ("Низкий", "Низкая", "Низкое", "Low"),
        "minimal": ("Низкий", "Низкая", "Низкое", "Low"),
        "low": ("Низкий", "Низкая", "Низкое", "Low"),
        "medium": ("Средний", "Средняя", "Среднее", "Medium"),
        "high": ("Высокий", "Высокая", "Высокое", "High"),
        "xhigh": ("Высокий", "Высокая", "Высокое", "High"),
    }
    DEFAULT_EFFORT = "low"
    _MENU_ITEMS = '.cdk-overlay-pane [role^=menuitem], [role=menu] [role^=menuitem]'

    async def set_effort(self, ws, effort: Optional[str]) -> Optional[str]:
        """Pick the level on this page, never infer it from another account/tab.

        Adapter instances are shared by all workers. A cached Python attribute
        can silently leave one account on High when another requested Low.
        """
        effort = (effort or self.DEFAULT_EFFORT).strip().lower()
        labels = self.EFFORT_LABELS.get(effort)
        if not labels:
            return None
        # MEASURED 2026-12-24: accounts without a plan have no levels at all, only "Auto" and three
        # locked modes. Looking for a level took 3-4 s of every request, and the menu stayed open.
        # The page remembers that it has none (for an hour, until it is loaded again).
        pos = await cdp.evaluate(ws, """(() => {
            if (window.__sfNoLevels && Date.now() - window.__sfNoLevels < 3600000) return null;
            const b = [...document.querySelectorAll('button')]
                .find(b => /Выбор режима|mode picker|choose.*mode|select.*mode/i.test(b.getAttribute('aria-label') || ''));
            if (!b) return null; const r = b.getBoundingClientRect();
            return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        })()""", timeout=8)
        if not isinstance(pos, dict):
            return None   # the menu differs when logged out — no level is selected
        await cdp.click_at(ws, pos["x"], pos["y"])
        item = None
        expanded = False
        listed = 0
        for _ in range(10):
            await asyncio.sleep(0.25)
            item = await cdp.evaluate(ws, """(() => {
                const want = %s;
                const it = [...document.querySelectorAll('.cdk-overlay-pane [role=menuitem]')]
                    .filter(e => e.offsetParent)
                    .find(e => want.some(w => (e.innerText || '').trim().startsWith(w)));
                if (!it) return null; const r = it.getBoundingClientRect();
                return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
            })()""" % json.dumps(list(labels)), timeout=8)
            if isinstance(item, dict):
                break
            if not expanded:
                # Expand the "Уровень рассуждений" (reasoning level) section if it is collapsed
                sub = await cdp.evaluate(ws, """(() => {
                    const e = [...document.querySelectorAll('.cdk-overlay-pane [role=menuitem]')].filter(e => e.offsetParent)
                        .find(e => /^(Уровень рассуждений|Thinking level|Reasoning)/i.test((e.innerText || '').trim())
                                   && (e.innerText || '').trim().length < 40);
                    if (!e) return null; const r = e.getBoundingClientRect();
                    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
                })()""", timeout=8)
                if isinstance(sub, dict):
                    expanded = True
                    await cdp.click_at(ws, sub["x"], sub["y"])
                    continue
                # The whole menu is there (same length twice) and has neither a level nor a submenu
                count = await cdp.evaluate(ws, "[...document.querySelectorAll('%s')].filter(e => "
                                               "e.getBoundingClientRect().width > 0).length" % self._MENU_ITEMS, timeout=5)
                if isinstance(count, int) and count >= 2 and count == listed:
                    await cdp.evaluate(ws, "window.__sfNoLevels = Date.now()", timeout=5)
                    break
                listed = count
        if isinstance(item, dict):
            # A menu state check costs one quick DOM read and avoids a click,
            # menu re-render, and selection verification when the requested
            # effort is already active. This is common for the default Low.
            selected = await cdp.evaluate(ws, """(() => {
                const want = %s;
                return [...document.querySelectorAll('.cdk-overlay-pane [role=menuitem]')]
                    .some(e => e.offsetParent && e.classList.contains('selected')
                        && want.some(w => (e.innerText || '').trim().startsWith(w)));
            })()""" % json.dumps(list(labels)), timeout=5)
            if not selected:
                await cdp.click_at(ws, item["x"], item["y"])
                await asyncio.sleep(0.4)
        # Close the menu if it stayed open
        if await cdp.evaluate(ws, "!!document.querySelector('%s')" % self._MENU_ITEMS, timeout=5):
            await cdp.key(ws, "Escape", "Escape", 27)
        return effort if isinstance(item, dict) else None

    async def verify_clean_chat(self, ws) -> bool:
        return await cdp.evaluate(ws, """(() => {
            const p = location.pathname.replace(/\\/+$/, '');
            return (p === '/app' || p === '') && document.querySelectorAll(__TURNS__).length === 0
                && [...document.querySelectorAll(__INPUT__)].some(e => e.offsetWidth && e.offsetHeight)
                && ![...document.querySelectorAll('button')].some(b => __STOP__.test(b.getAttribute('aria-label') || ''));
        })()""".replace("__STOP__", _STOP_RE)
            .replace("__TURNS__", json.dumps(f"{GEMINI_ANSWER}, {GEMINI_QUESTION}"))
            .replace("__INPUT__", json.dumps(GEMINI_INPUT)), timeout=8) is True

    async def is_fresh_chat(self, ws) -> bool:
        if not await self.verify_clean_chat(ws):
            return False
        # A pre-warmed page must be in temporary mode. If the button has not appeared yet
        # (cold load) the page does NOT count as clean — the only exception is a definite logged-out mode.
        if await cdp.evaluate(ws, _TEMP_STATE_JS, timeout=5):
            return True
        return bool(await cdp.evaluate(ws, _LOGGED_OUT_JS, timeout=5))

    QUESTION_WAIT = 4.0

    SEND_ENABLE_WAIT = 15      # seconds
    SEND_SELECTOR = GEMINI_SEND

    async def send_prompt(self, ws, prompt_text: str) -> bool:
        """Sends the text and makes sure the page kept it.

        MEASURED 2026-12-24 (#1): a page open for hours took the text, showed the stop button for
        3 s and dropped the message: no question, no answer, no error, no request to Google. The
        request then waited 30 s for an answer. One full load cured the page (answer in 2 s). A
        kept question shows within 0.5 s on all five accounts. The page is loaded afresh here, and
        the request goes to another worker: its attachments and effort are gone from this page.
        """
        if not await self._type_and_send(ws, prompt_text):
            return False
        shown = f"document.querySelectorAll({json.dumps(GEMINI_QUESTION + ', ' + GEMINI_ANSWER)}).length > 0"
        deadline = time.monotonic() + self.QUESTION_WAIT
        while not await cdp.evaluate(ws, shown, timeout=5):
            if time.monotonic() > deadline:
                log.warning("gemini: the page dropped the message — loading it afresh")
                await self.goto(ws, GEMINI_HOME)
                raise RuntimeError("gemini: the page dropped the message")
            await asyncio.sleep(0.2)
        return True

    async def _type_and_send(self, ws, prompt_text: str) -> bool:
        """Types the text into the Quill editor and sends it.

        MEASURED (agent CLI): on a large request such as a 12k-character system prompt +
        12 tools + a 200-line Glob result, `insertText` took 11-19 s while send confirmation
        waited only ~1 s — the text stayed in the field and the request ended as "not sent".
        Now: (1) the text is set in one go (Quill accepts it quickly), falling back to
        `insertText`; (2) we wait for the Send button to become enabled and click it with
        a real mouse; (3) we wait up to 10 s for the send to register, retrying with Enter
        if needed.
        """
        # 1) Focus the field and select its contents (so leftover text gets replaced)
        focus_js = f"""(() => {{
            const vis = e => e.offsetParent !== null;
            const el = Array.from(document.querySelectorAll({json.dumps(GEMINI_INPUT)})).filter(vis).pop();
            if (!el) return false;
            el.focus();
            const range = document.createRange();
            range.selectNodeContents(el);
            const sel = window.getSelection();
            sel.removeAllRanges(); sel.addRange(range);
            return true;
        }})()"""
        if not await cdp.evaluate(ws, focus_js, timeout=10):
            return False
        submitted_before = await cdp.evaluate(ws, f"document.querySelectorAll({json.dumps(GEMINI_QUESTION)}).length", timeout=5) or 0
        want = len("".join(prompt_text.split()))
        # 2) FASTEST: the editor's own Quill object (`.ql-container.__quill`) — `setText`
        #    sets 47k characters in 0.12 s (MEASURED; Input.insertText took 16-44 s).
        #    With the 'user' source the Angular state and the Send button get updated.
        how = "quill"
        quill_js = f"""(() => {{
            const ed = document.querySelector({json.dumps(GEMINI_INPUT)});
            const c = ed && ed.closest('.ql-container');
            const q = c && (c.__quill || (window.Quill && window.Quill.find && window.Quill.find(c)));
            if (!q || !q.setText) return -1;
            q.setText({json.dumps(prompt_text)}, 'user');
            try {{ q.setSelection(q.getLength(), 0, 'user'); }} catch (e) {{}}
            return (ed.innerText || '').replace(/\\s+/g, '').length;
        }})()"""
        try:
            qgot = int(await cdp.evaluate(ws, quill_js, timeout=30) or -1)
        except Exception:
            qgot = -1
        if qgot < want * 0.98:
            # 3) Fallback: the browser's own Input.insertText command (slow but reliable)
            how = "cdp"
            await cdp.evaluate(ws, focus_js, timeout=10)
            try:
                await cdp.call(ws, "Input.insertText", {"text": prompt_text}, timeout=60)
            except Exception:
                how = "insert"
        got_js = f"""(() => {{ const el = document.querySelector({json.dumps(GEMINI_INPUT)});
            return el ? (el.innerText || '').replace(/\\s+/g, '').length : 0; }})()"""
        got = 0
        for _ in range(10):
            got = int(await cdp.evaluate(ws, got_js, timeout=10) or 0)
            if got >= want * 0.98:
                break
            await asyncio.sleep(0.3)
        if got < want * 0.98:
            how = "insert"
            await cdp.evaluate(ws, focus_js, timeout=10)
            ok = await cdp.evaluate(ws, f"document.execCommand('insertText', false, {json.dumps(prompt_text)})", timeout=60)
            if not ok:
                return False

        sent_js = f"""(() => {{
            if (document.querySelectorAll({json.dumps(GEMINI_QUESTION)}).length > {int(submitted_before)}) return true;
            if (document.querySelectorAll({json.dumps(GEMINI_ANSWER)}).length > 0) return true;
            if ([...document.querySelectorAll('button')].some(b => {_STOP_RE}.test(b.getAttribute('aria-label') || ''))) return true;
            const el = document.querySelector({json.dumps(GEMINI_INPUT)});
            return el ? (el.innerText || '').trim().length === 0 : false;
        }})()"""
        btn_js = f"""(() => {{
            const b = document.querySelector({json.dumps(GEMINI_SEND)});
            if (!b) return null;
            if (b.disabled || b.getAttribute('aria-disabled') === 'true') return 'disabled';
            const r = b.getBoundingClientRect();
            return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
        }})()"""

        async def confirm_sent(sec: float) -> bool:
            # Inspect immediately: the old half-second sleep ran even when
            # the provider had already accepted this prompt. Polling changes
            # latency, not the confirmation signal or retry time budget.
            return await self.wait_until(ws, sent_js, timeout=sec, interval=0.1)

        for attempt in range(2):
            pos = None
            for i in range(self.SEND_ENABLE_WAIT * 2):    # wait for the button to become enabled (large text, upload)
                pos = await cdp.evaluate(ws, btn_js, timeout=8)
                if isinstance(pos, dict) or (pos != "disabled" and i >= 19):
                    break
                await asyncio.sleep(0.5)
            if pos == "disabled":
                # The page itself refuses to send (an upload that never ends): Enter is refused as well.
                # 2026-12-26: Enter and 10 s of waiting, four times over, kept a photo edit on one account for 76 s.
                log.warning("gemini: the send button stayed disabled for %d s", self.SEND_ENABLE_WAIT)
                return False
            if isinstance(pos, dict):
                await cdp.click_at(ws, pos["x"], pos["y"])
            else:
                await cdp.key(ws, "Enter", "Enter", 13)
            if await confirm_sent(10.0 if attempt == 0 else 6.0):
                return True
            log.warning("gemini: send not confirmed (%s, attempt %d)", how, attempt + 1)
        return False

    async def regenerate_response(self, ws) -> bool:
        """Use the latest answer's Redo control once for technical failures.

        Gemini labels the circular-arrow icon "Redo" (not "Regenerate").
        Never choose a generic refresh icon elsewhere on the page or retry a
        content-policy refusal; the worker calls this only for technical errors.
        """
        if await self.detect_challenge(ws):
            return False
        pos = await cdp.evaluate(ws, r"""(() => {
            const visible = e => !!(e.offsetWidth || e.offsetHeight);
            if ([...document.querySelectorAll('button')].some(b => visible(b)
                    && /stop|останов/i.test(b.getAttribute('aria-label') || ''))) return null;
            const last = [...document.querySelectorAll('model-response, [data-test-id="model-response"]')].pop();
            const scope = last || document.querySelector('[role="alert"], .error-message');
            if (!scope) return null;
            const labels = /^(redo|retry|try again|regenerate( response)?|повторить( попытку)?|попробовать (еще|ещё) раз|сгенерировать заново)$/i;
            const b = [...scope.querySelectorAll('button')].find(b => visible(b) && !b.disabled
                && b.getAttribute('aria-disabled') !== 'true' && !b.closest('pre, code')
                && labels.test((b.getAttribute('aria-label') || b.getAttribute('title') || b.innerText || '').trim()));
            if (!b) return null;
            const r = b.getBoundingClientRect();
            return {x:r.left + r.width/2, y:r.top + r.height/2};
        })()""", timeout=5)
        if not isinstance(pos, dict):
            return False
        await cdp.click_at(ws, pos["x"], pos["y"])
        # Current Gemini opens a menu: Longer / Shorter / Try again. The
        # circular icon alone does not regenerate. Pick only its exact retry
        # entry, without changing the model or answer style.
        retry_js = r"""(() => {
            const labels = /^(redo|retry|try again|повторить|попробовать (еще|ещё) раз)$/i;
            const b = [...document.querySelectorAll('[role="menuitem"]')].find(e =>
                (e.offsetWidth || e.offsetHeight) && e.getAttribute('aria-disabled') !== 'true'
                && labels.test((e.innerText || e.getAttribute('aria-label') || '').trim()));
            if (!b) return null;
            const r = b.getBoundingClientRect();
            return {x:r.left + r.width/2, y:r.top + r.height/2};
        })()"""
        started_js = r"""(() => {
            const visible = e => !!(e.offsetWidth || e.offsetHeight);
            return [...document.querySelectorAll('button')].some(b => visible(b)
                && /stop|останов/i.test(b.getAttribute('aria-label') || ''));
        })()"""
        # The menu animates in, so one immediate DOM inspection can miss it.
        for _ in range(15):
            retry = await cdp.evaluate(ws, retry_js, timeout=5)
            if isinstance(retry, dict):
                await cdp.click_at(ws, retry["x"], retry["y"])
                break
            if await cdp.evaluate(ws, started_js, timeout=5):
                return True  # Older Gemini starts the retry directly.
            await asyncio.sleep(.1)
        else:
            await cdp.key(ws, "Escape", "Escape", 27)
            return False
        # Do not reread the old completed answer while the retry is starting.
        return await self.wait_until(ws, started_js, timeout=3, interval=.1)

    async def read_response(self, ws, timeout: int = 45) -> Optional[str]:
        script = """(() => {
            const READ = __READ__;
            const generating = [...document.querySelectorAll('button')]
                .some(b => __STOP__.test(b.getAttribute('aria-label') || ''));
            const rs = document.querySelectorAll(__ANSWER__);
            const last = rs[rs.length - 1];
            let answer = '';
            if (last && last.tagName !== 'MODEL-RESPONSE') {
                // New layout: the block itself, without the action bar, the code headers and the
                // scrollbars around the code (their labels would join the answer).
                const extra = [...last.querySelectorAll('[role="toolbar"], [data-suppress-highlight-to-ask], '
                    + '[aria-hidden="true"]')].map(e => [e, e.style.display]);
                try {
                    extra.forEach(([e]) => { e.style.display = 'none'; });
                    answer = READ(last.querySelector('[data-inline-copy-host]') || last);
                } finally {
                    extra.forEach(([e, d]) => { e.style.display = d; });
                }
            } else if (last) {
                const md = last.querySelector('message-content .markdown')
                        || last.querySelector('.markdown')
                        || last.querySelector('message-content');
                answer = md ? READ(md) : '';
            }
            // If a limit/error block shows up instead of an answer, return it as text —
            // the pool classifies it as a quota/provider error (no idle 45 s wait).
            if (!answer && !generating) {
                // Only the model answer and error/alert blocks — the user's question
                // (user-query) is excluded from the search: otherwise a word like "лимит"
                // in the question would fake a "quota exhausted".
                const tail = [...document.querySelectorAll(__ANSWER__ + ', [role=alert], mat-snack-bar-container, .error-message')]
                    .map(e => e.innerText || '').join(' ').slice(-800);
                const HINTS = ["reached your limit", "limit reached", "try again later",
                               "something went wrong", "too many requests",
                               "достигли лимита", "попробуйте позже", "что-то пошло не так"];
                for (const h of HINTS) {
                    if (tail.toLowerCase().indexOf(h) >= 0) return { answer: h, generating: false };
                }
            }
            return { answer: answer, generating: generating };
        })()""".replace("__READ__", READ_TEXT_JS).replace("__STOP__", _STOP_RE).replace("__ANSWER__", json.dumps(GEMINI_ANSWER))
        raw = await self.poll_answer(ws, script, timeout=timeout, initial_delay=1.0)
        return _fix_code_labels(raw) if raw else raw

    def partial_text(self, text: str) -> str:
        text = self.clean_text(text)
        return _fix_code_labels(text) if text else text

    # --- File attachment ------------------------------------------------------

    # On the account's first upload Google shows the "Создание контента на основе изображений и
    # файлов" agreement dialog ("Отмена" / "Принять"). The owner accepts it (it was accepted
    # via VNC) — the adapter NEVER ACCEPTS the agreement ITSELF: it closes the dialog and
    # reports the upload as failed.
    _CONSENT_JS = """(() => {
        const d = [...document.querySelectorAll('mat-dialog-container')].find(e => e.offsetParent
            && /на основе изображений и файлов|based on images and files/i.test(e.innerText || ''));
        if (!d) return false;
        const b = [...d.querySelectorAll('button')].find(b => /^(Отмена|Cancel)$/i.test((b.innerText || '').trim()));
        if (b) b.click();
        return true;
    })()"""

    # MEASURED: the base `upload_state` also counted HIDDEN `mat-progress-spinner` elements
    # on the page as "uploading" — every attachment waited out the 40 s timeout. Here the
    # signal is the `uploader-file-preview` chips in the composer (images and documents alike),
    # and busy means only a visible spinner (it shows for ~1 s after a paste).
    _UPLOAD_STATE_JS = """(() => {
        const area = document.querySelector('input-area-v2') || document.body;
        const tiles = [...document.querySelectorAll('[data-test-id="attachment-tile"]')];
        if (tiles.length) {   // second layout: "Uploading shape.png" is a label beside the tile
            const list = tiles[0].closest('ul') || tiles[0].parentElement;
            const busy = [...list.querySelectorAll('div[aria-label], span[aria-label], [role="progressbar"]')]
                .some(e => e.getAttribute('role') === 'progressbar'
                    || /^(uploading|загру|отправ)/i.test(e.getAttribute('aria-label') || ''));
            return { imgs: tiles.length, named: 0, busy };
        }
        const chips = area.querySelectorAll('uploader-file-preview').length;
        const busy = [...area.querySelectorAll('mat-spinner, mat-progress-spinner, mat-progress-bar, [role="progressbar"]')]
            .some(e => e.offsetParent !== null);
        return { imgs: chips, named: 0, busy };
    })()"""

    async def upload_state(self, ws, names) -> dict:
        try:
            st = await cdp.evaluate(ws, self._UPLOAD_STATE_JS, timeout=15)
        except Exception:
            st = None
        if not isinstance(st, dict):
            return {"imgs": 0, "named": 0, "busy": False}
        return {"imgs": int(st.get("imgs") or 0), "named": 0, "busy": bool(st.get("busy"))}

    _ATTACH_DIAG_JS = """(() => ({
        path: location.pathname,
        editors: [...document.querySelectorAll('rich-textarea .ql-editor, [data-test-id="prompt-input"]')].filter(e => e.offsetParent).length,
        chips: document.querySelectorAll('uploader-file-preview, [data-test-id="attachment-tile"]').length,
        overlays: [...document.querySelectorAll('mat-dialog-container, .cdk-overlay-pane, mat-snack-bar-container')]
            .filter(e => e.offsetParent).map(e => (e.innerText || '').trim().slice(0, 80)),
    }))()"""

    async def _consent_blocked(self, ws) -> bool:
        try:
            return bool(await cdp.evaluate(ws, self._CONSENT_JS, timeout=5))
        except Exception:
            return False

    async def upload_order(self, ws):
        """MEASURED 2026-12-24 (#3): the second layout ignores a synthetic paste and drop, and its
        file input is always there. The order is chosen per page: the accounts share this adapter,
        so the method remembered from one layout would cost the other 12 s."""
        second = await cdp.evaluate(ws, "!!document.querySelector('[data-test-id=\"prompt-input\"]')", timeout=5)
        return ("input", "paste", "drop") if second is True else self.UPLOAD_METHODS

    async def attach_files(self, ws, paths, images_only: bool = False, timeout: float = 40.0) -> bool:
        """The base mechanism + two Gemini-specific cases.

        * Agreement dialog — never accepted (see above), the request is aborted.
        * MEASURED: once both paste and drop failed, while the next 4 attempts
          (new chat + paste) each worked in ~2.4 s. Cause unknown — the state is
          logged, the page is reloaded from /app and it retries ONCE.
        """
        for attempt in (1, 2):
            ok = await super().attach_files(ws, paths, images_only=images_only, timeout=timeout)
            if await self._consent_blocked(ws):
                log.warning("gemini: upload agreement not accepted — the owner must click "
                            "'Принять' via VNC; attachment cancelled")
                await self.clear_attachments(ws)
                return False
            if ok or attempt == 2:
                return ok
            try:
                state = await cdp.evaluate(ws, self._ATTACH_DIAG_JS, timeout=5)
            except Exception as e:
                state = repr(e)
            log.warning("gemini: attachment failed (%s) — reloading the page and retrying", state)
            await self.clear_attachments(ws)
            await self.goto(ws, GEMINI_HOME)
            await asyncio.sleep(1.0)
            await self.reset_chat(ws)
        return False

    async def clear_attachments(self, ws, timeout: float = 8.0) -> int:
        """Removes chips ONE BY ONE. The base loop clicks 8 times inside one JS call —
        Gemini removes a chip asynchronously, so the same button got clicked 8 times and
        the remaining chips stayed (measured: "8 removed" for a single chip)."""
        js = """(() => {
            const chip = document.querySelector('input-area-v2 uploader-file-preview');
            const tile = document.querySelector('[data-test-id="attachment-tile"]');
            const b = chip ? chip.querySelector(%s)
                : tile && (tile.closest('li') || tile.parentElement || tile).querySelector(
                    'button[aria-label^="Remove" i], button[aria-label^="Удалить" i], button[aria-label*="закрыть" i]');
            if (!b) return false; b.click(); return true;
        })()""" % json.dumps(self.ATTACHMENT_REMOVE)
        n = 0
        for _ in range(8):
            try:
                if not await cdp.evaluate(ws, js, timeout=timeout):
                    break
            except Exception:
                break
            n += 1
            await asyncio.sleep(0.4)
        if n:
            log.info("gemini: removed %d attachment(s) from the composer", n)
        return n

    # --- Image generation result ---------------------------------------------

    # Images are taken ONLY from the last <model-response>: an image the user sent
    # (for editing) lives in <user-query> and must not be part of the result.
    _IMAGES_JS = """(() => {
        const rs = document.querySelectorAll('model-response, [data-test-id="model-response"]');
        const last = rs[rs.length - 1];
        if (!last) return [];
        return [...last.querySelectorAll('img')].filter(i => {
            if (i.closest('user-query, [data-test-id="user-query"]')) return false;
            if (!i.complete || i.naturalWidth < 200 || i.naturalHeight < 200) return false;
            const s = i.currentSrc || i.src || '';
            return s.startsWith('http') || s.startsWith('blob:') || s.startsWith('data:image');
        }).map(i => i.currentSrc || i.src).slice(-4);
    })()"""

    async def read_images(self, ws, timeout: float = 15.0) -> list[str]:
        try:
            out = await cdp.evaluate(ws, self._IMAGES_JS, timeout=timeout)
        except Exception:
            return []
        return [u for u in (out or []) if isinstance(u, str)]

    _GENERATING_JS = ("[...document.querySelectorAll('button')].some(b => __STOP__.test(b.getAttribute('aria-label') || ''))"
                      .replace("__STOP__", _STOP_RE))

    async def generation_done(self, ws) -> bool:
        try:
            return not await cdp.evaluate(ws, self._GENERATING_JS, timeout=5)
        except Exception:
            return False

    async def finished_without_image(self, ws) -> bool:
        """The answer is finished but there is no image (the model refused or answered in text).

        MEASURED: the stop button disappears BEFORE the image finishes loading, and the
        answer contains a hidden "Ответ Gemini" heading — so a present `generated-image`
        counts as unfinished and the text is taken from .markdown only.
        """
        try:
            return bool(await cdp.evaluate(ws, """(() => {
                const generating = %s;
                const rs = document.querySelectorAll('model-response, [data-test-id="model-response"]');
                const last = rs[rs.length - 1];
                if (generating || !last) return false;
                if (last.querySelector('generated-image, single-image')) return false;
                if (last.tagName !== 'MODEL-RESPONSE') {   // second layout: a picture has its own buttons
                    const own = last.querySelector('[data-inline-copy-host]');
                    return !!own && !last.querySelector('img, [data-test-id="edit-image-button"], [role="progressbar"]')
                        && (own.innerText || '').trim().length > 0;
                }
                const md = last.querySelector('message-content .markdown');
                return !!md && (md.innerText || '').trim().length > 0;
            })()""" % self._GENERATING_JS, timeout=5))
        except Exception:
            return False

    async def download_images(self, ws, urls) -> list[tuple[str, str]]:
        """MEASURED: the Gemini image sits at a `blob:` URL that is revoked once loaded —
        `fetch` fails with "Failed to fetch". The image is drawn from the page's <img> onto a
        canvas and exported as PNG (the blob belongs to this page — the canvas is not "tainted")."""
        out: list[tuple[str, str]] = []
        rest = []
        for u in urls:
            if not u.startswith("blob:"):
                rest.append(u)
                continue
            data = await cdp.evaluate(ws, """(() => {
                const i = [...document.querySelectorAll('model-response img, [data-test-id="model-response"] img')]
                    .find(i => (i.currentSrc || i.src) === %s);
                if (!i || !i.naturalWidth) return null;
                const c = document.createElement('canvas');
                c.width = i.naturalWidth; c.height = i.naturalHeight;
                c.getContext('2d').drawImage(i, 0, 0);
                try { return c.toDataURL('image/png'); } catch (e) { return null; }
            })()""" % json.dumps(u), timeout=60)
            if isinstance(data, str) and data.startswith("data:image"):
                head, _, payload = data.partition(",")
                out.append((head[5:].split(";")[0], payload))
            else:
                log.warning("gemini: could not extract the image via canvas")
        return out + (await super().download_images(ws, rest) if rest else [])

    # --- Chat history cleanup --------------------------------------------------
    #
    # POLICY: "all" — confirmed by the owner: ALL chats on the Gemini account are
    # disposable. Requests run in temporary chats and never reach the list, so every
    # chat in the list is test leftovers or a request where temporary mode failed to
    # turn on: background cleanup keeps none of them either (`CLEANUP_KEEP = 0`).
    CLEANUP_POLICY = "all"
    CLEANUP_KEEP = 0

    # MEASURED (production, Russian UI):
    #   * the Chrome window is narrow (viewport ~952x449) — Gemini serves the "mobile" layout:
    #     the list lives in an overlay drawer (`mat-sidenav`) whose open state persists and
    #     blocks the page on later requests. So during cleanup the viewport is set to
    #     1280x800 (`Emulation.setDeviceMetricsOverride`): there the side panel is
    #     `bard-sidenav` (`collapsed` class when closed), the open button is
    #     `[data-test-id=side-nav-sparkle-button]` ("Открыть боковую панель");
    #   * row: `a[href^="/app/<id>"]` inside `[data-test-id=conversation]` — with the panel
    #     closed the row is EMPTY (only Angular comments). Scrolling the list down loads
    #     more rows (28 -> 46);
    #   * menu: the row's `[data-test-id=actions-menu-button] button` ("<name>: дополнительные
    #     параметры") — opens with a DOM click without hover; items Поделиться / Закрепить /
    #     Переименовать / Добавить в блокнот / Удалить (`[data-test-id=delete-button]`);
    #   * confirmation: `mat-dialog-container` "Удалить чат?" — buttons "Отмена" / "Удалить"
    #     (no data-test-id, matched by text). After the click the row disappears in ~0.5 s.
    #   * notebooks in the "Блокноты" section are not chats — they are left alone.

    _ROW_SEL = '[data-test-id=conversation] a[href^="/app/"]'

    _OPEN_PANEL_JS = """(() => {
        const sn = document.querySelector('bard-sidenav');
        if (!sn) return 'no_sidenav';
        if (!/\\bcollapsed\\b/.test(String(sn.className))) return 'open';
        const b = document.querySelector('[data-test-id=side-nav-sparkle-button]')
            || [...document.querySelectorAll('button')].find(e => e.offsetParent
                && /Открыть боковую панель|Open sidebar|Expand menu/i.test(e.getAttribute('aria-label') || ''));
        if (!b) return 'no_button';
        b.click(); return 'opened';
    })()"""

    _CLOSE_PANEL_JS = """(() => {
        const b = [...document.querySelectorAll('button')].find(e => e.offsetParent
            && /Закрыть боковую панель|Close sidebar|Collapse menu/i.test(e.getAttribute('aria-label') || ''));
        if (!b) return false; b.click(); return true;
    })()"""

    # Whether the narrow-window drawer is left open (it blocks the page)
    _DRAWER_OPEN_JS = "!!document.querySelector('mat-sidenav.mat-drawer-opened')"

    _ROWS_JS = """(() => [...document.querySelectorAll('%s')].filter(a => a.offsetParent)
        .map(a => ({ href: a.getAttribute('href'), title: (a.innerText || '').trim().slice(0, 80) })))()""" % _ROW_SEL

    _COUNT_JS = "[...document.querySelectorAll('%s')].filter(a => a.offsetParent).length" % _ROW_SEL

    # Scrolls the list to the end (to load further rows) and returns the count
    _SCROLL_JS = """(() => {
        const rows = [...document.querySelectorAll('%s')].filter(a => a.offsetParent);
        let el = rows[rows.length - 1], cont = null;
        while (el) { if (el.scrollHeight > el.clientHeight + 20 && el.clientHeight > 100) { cont = el; break; }
                     el = el.parentElement; }
        if (cont) cont.scrollTop = cont.scrollHeight;
        else if (rows.length) rows[rows.length - 1].scrollIntoView({ block: 'end' });
        return rows.length;
    })()""" % _ROW_SEL

    _MENU_DELETE_JS = """(() => {
        const it = [...document.querySelectorAll('.cdk-overlay-pane [data-test-id=delete-button], .cdk-overlay-pane [role=menuitem]')]
            .find(e => e.offsetParent !== null && (e.getAttribute('data-test-id') === 'delete-button'
                       || /^(Удалить|Delete)$/i.test((e.innerText || '').trim())));
        if (!it) return false; it.click(); return true; })()"""

    _CONFIRM_JS = """(() => {
        const b = [...document.querySelectorAll('mat-dialog-container button')]
            .find(e => e.offsetParent !== null && /^(Удалить|Delete)$/i.test((e.innerText || '').trim()));
        if (!b) return false; b.click(); return true; })()"""

    _CANCEL_JS = """(() => {
        const b = [...document.querySelectorAll('mat-dialog-container button')]
            .find(e => e.offsetParent !== null && /^(Отмена|Cancel)$/i.test((e.innerText || '').trim()));
        if (b) { b.click(); return true; } return false; })()"""

    @classmethod
    def _has_href_js(cls, href: str) -> str:
        return "!!document.querySelector('[data-test-id=conversation] a[href=%s]')" % json.dumps(href)

    @classmethod
    def _open_menu_js(cls, href: str) -> str:
        return """(() => {
            const a = document.querySelector('[data-test-id=conversation] a[href=%s]');
            const row = a && a.closest('[data-test-id=conversation]');
            if (!row) return false;
            row.scrollIntoView({ block: 'center' });
            const b = row.querySelector('[data-test-id=actions-menu-button] button');
            if (!b) return false; b.click(); return true; })()""" % json.dumps(href)

    async def _wide_panel(self, ws) -> bool:
        """Wide viewport and an open side panel. `True` — chat rows are visible."""
        await cdp.call(ws, "Emulation.setDeviceMetricsOverride",
                       {"width": 1280, "height": 800, "deviceScaleFactor": 1, "mobile": False}, timeout=10)
        state = None
        for _ in range(20):
            await asyncio.sleep(0.5)
            if await self._count(ws):
                return True
            if state != "opened":
                state = await cdp.evaluate(ws, self._OPEN_PANEL_JS, timeout=10)
        log.info("gemini: cleanup — chat rows not visible (panel: %s)", state)
        return False

    async def _restore_view(self, ws) -> None:
        """Closes the panel and restores the viewport (so the drawer does not block the page)."""
        try:
            await self._close_overlays(ws)
            await cdp.evaluate(ws, self._CLOSE_PANEL_JS, timeout=10)
            await asyncio.sleep(0.8)
        except Exception as e:
            log.warning("gemini: could not close the panel: %s", e)
        try:
            await cdp.call(ws, "Emulation.clearDeviceMetricsOverride", {}, timeout=10)
            await asyncio.sleep(1.0)
            if await cdp.evaluate(ws, self._DRAWER_OPEN_JS, timeout=10):
                await cdp.evaluate(ws, self._CLOSE_PANEL_JS, timeout=10)
                await asyncio.sleep(0.8)
                if await cdp.evaluate(ws, self._DRAWER_OPEN_JS, timeout=10):
                    log.warning("gemini: the side panel in the narrow window stayed open")
        except Exception as e:
            log.warning("gemini: could not restore the viewport: %s", e)

    async def _count(self, ws) -> int:
        return int(await cdp.evaluate(ws, self._COUNT_JS, timeout=10) or 0)

    async def _load_rows(self, ws, max_rounds: int = 12) -> tuple[list, bool]:
        """Loads the list to the end. Returns: (rows, fully loaded)."""
        prev, stable = -1, 0
        for _ in range(max_rounds):
            n = int(await cdp.evaluate(ws, self._SCROLL_JS, timeout=10) or 0)
            stable = stable + 1 if n == prev else 0
            if stable >= 2:
                break
            prev = n
            await asyncio.sleep(0.8)
        rows = await cdp.evaluate(ws, self._ROWS_JS, timeout=10)
        return (rows if isinstance(rows, list) else []), stable >= 2

    async def _close_overlays(self, ws) -> None:
        try:
            if not await cdp.evaluate(ws, self._CANCEL_JS, timeout=5):
                await cdp.key(ws, "Escape", "Escape", 27)
        except Exception:
            pass
        await asyncio.sleep(0.5)

    async def plan_old_chats(self, ws, keep: int = 0) -> dict:
        """DRY RUN: counts what would be deleted. The top of the list holds the newest chats."""
        try:
            rows, complete = ([], True)
            if await self._wide_panel(ws):
                rows, complete = await self._load_rows(ws)
        finally:
            await self._restore_view(ws)
        keep = max(0, keep)
        return {"delete": rows[keep:], "protect": rows[:keep], "skip": [],
                "ledger_size": None, "rows": len(rows), "complete": complete}

    async def _delete_href(self, ws, href: str) -> bool:
        """Deletes one chat. Success means that `href` disappeared from the list."""
        if not await cdp.evaluate(ws, self._open_menu_js(href)):
            log.warning("gemini: delete — menu button not found %s", href[-8:])
            return False
        await asyncio.sleep(0.8)
        if not await cdp.evaluate(ws, self._MENU_DELETE_JS):
            log.warning("gemini: delete — no 'Удалить' in the menu %s", href[-8:])
            await self._close_overlays(ws)
            return False
        await asyncio.sleep(0.8)
        if not await cdp.evaluate(ws, self._CONFIRM_JS):
            log.warning("gemini: delete — confirmation dialog did not appear %s", href[-8:])
            await self._close_overlays(ws)
            return False
        for _ in range(20):
            await asyncio.sleep(0.5)
            if not await cdp.evaluate(ws, self._has_href_js(href)):
                return True
        log.warning("gemini: delete — still in the list after 10 s %s", href[-8:])
        await self._close_overlays(ws)
        return False

    async def delete_old_chats(self, ws, keep: int = 0, max_per_run: int = 40) -> int:
        """Deletes chats starting from the END of the list (the oldest); the top `keep` stay.

        Policy "all" (see above). At most `max_per_run` per call — so the worker lock
        is not held for long. Stops after three consecutive failures (the UI has
        changed). Finally the panel is closed and the viewport restored.
        """
        keep = max(0, keep)
        deleted, failures = 0, 0
        try:
            if not await self._wide_panel(ws):
                return 0
            await self._load_rows(ws)
            while deleted < max_per_run:
                rows = await cdp.evaluate(ws, self._ROWS_JS, timeout=10)
                rows = rows if isinstance(rows, list) else []
                if len(rows) <= keep:
                    # None left on screen — are there more not yet loaded below?
                    await cdp.evaluate(ws, self._SCROLL_JS, timeout=10)
                    await asyncio.sleep(1.0)
                    if await self._count(ws) <= keep:
                        break
                    continue
                try:
                    ok = await self._delete_href(ws, str(rows[-1].get("href") or ""))
                except Exception as e:
                    log.warning("gemini: error while deleting a chat: %s", e)
                    await self._close_overlays(ws)
                    ok = False
                if ok:
                    deleted, failures = deleted + 1, 0
                else:
                    failures += 1
                    if failures >= 3:
                        log.warning("gemini: chat was not deleted (the UI may have changed) — stopping")
                        break
                await asyncio.sleep(0.3)
        finally:
            await self._restore_view(ws)
        if deleted:
            log.info("gemini: deleted %d chat(s)", deleted)
        return deleted


# MEASURED: the language name in a Gemini code block header ("Python") is read as a
# separate line and the fence has no language: "Python\n```\n...". The language name is
# moved onto the fence: "```python\n...".
_LABEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+#.\- ]{0,19}$")


def _fix_code_labels(text: str) -> str:
    """Only the language line before an OPENING fence is moved (code lines such as `fi` or
    `end` before a closing fence are left alone)."""
    lines = text.split("\n")
    out: list[str] = []
    in_code = False
    for line in lines:
        if line.strip().startswith("```"):
            if (not in_code and line.strip() == "```" and out
                    and _LABEL_RE.match(out[-1].strip()) and out[-1] == out[-1].lstrip()):
                lang = out.pop().strip().lower().replace(" ", "")
                line = "```" + lang
            in_code = not in_code
        out.append(line)
    return "\n".join(out)
