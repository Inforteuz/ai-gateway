"""Leonardo.ai: a reserve for one video clip a day, the owner's own use only.

Measured 2026-12-23 on a free account in the browser:
  * 150 tokens a day; a 6 s clip ("Auto Video") costs 90 with or without a start frame, so one clip a day;
  * the result came in under 15 s: 1344x768, 24 fps, 6.6 s, with sound and with C2PA metadata, which
    stays in the file (the site's terms forbid removing it);
  * the page remembers the last visit's text, start frame and format, and then ignores the ones in its
    address, so each is set on the page and checked; the start frame is a plain file input
    behind "Add reference" -> "Start frame" and is confirmed by itself once uploaded;
  * a generation's id is a time-ordered UUID (version 6), which tells a new clip from one the feed loaded late;
  * the card's "Download" button saves the original file; the card itself plays a small preview.

The site is not a worker: its tab weighs over 1 GB (an endless gallery on the home page), so it is opened
for one clip and closed after it. Nothing is ever sent without the price shown and "Private Mode" on.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from typing import Optional

import websockets

from .. import cdp
from .. import settings as cfg
from .flow_adapter import clip_seconds

log = logging.getLogger("cluster.leonardo")

PAGE = "https://app.leonardo.ai/generate?model=auto-preset-video"
SECONDS = 6
MAX_COST = 150          # a day's free tokens: a dearer clip is not the one measured above
PROMPT = 'textarea[placeholder^="Type a prompt"]'
BALANCE = '[aria-label="View token balance"]'
PRIVATE = '[role="switch"][aria-label="Private Mode"]'
REFUSED = re.compile(r"moderat|inappropriate|violat|content polic|not allowed|unsafe", re.I)

# The windows of a first visit. "Welcome" accepts the site's terms: the owner allowed this one window to be
# continued, now and whenever it returns (2026-12-23). Its newsletter checkbox is never touched, and no other
# window with a checkbox is answered.
WINDOWS_JS = """(() => { const press = (d, name) => { const b = Array.from(d.querySelectorAll('button'))
        .find(x => (x.innerText || x.getAttribute('aria-label') || '').trim() === name && !x.disabled);
        if (!b) return false; b.click(); return true; };
    for (const d of document.querySelectorAll('[role="dialog"]')) { const t = d.innerText || '';
        if (/Welcome to Leonardo/i.test(t) && /Terms of Service/i.test(t) && press(d, 'Continue')) return 'welcome';
        if (d.querySelector('input[type="checkbox"], [role="checkbox"]')) continue;
        if (/What brings you to Leonardo/i.test(t) && press(d, 'Skip')) return 'survey';
        if (/^\\s*Start here/i.test(t) && press(d, 'Close')) return 'tip'; }
    return ''; })()"""

# [[generation id, file name], ...] of the clips on the page, newest first
CLIPS_JS = """JSON.stringify(Array.from(document.querySelectorAll('video')).map(v =>
    (v.currentSrc || v.src || (v.querySelector('source') || {}).src || '').match(/\\/generations\\/([0-9a-f-]{36})\\/([^?]*)/))
    .filter(Boolean).map(m => [m[1], decodeURIComponent(m[2])]))"""

STATE_JS = f"""JSON.stringify((() => {{ const g = document.querySelector('button[aria-label="Generate"]');
    const n = e => e ? parseInt((e.innerText || '').replace(/[^0-9]/g, ''), 10) : NaN;
    const p = document.querySelector({json.dumps(PRIVATE)}), b = document.querySelector({json.dumps(BALANCE)});
    return {{host: location.host, path: location.pathname, prompt: !!document.querySelector({json.dumps(PROMPT)}),
        balance: n(b), cost: n(g), ready: !!g && !g.disabled, private: !!p && p.getAttribute('aria-checked') === 'true'}}; }})())"""

NOTICES_JS = """JSON.stringify(Array.from(document.querySelectorAll('[role="alert"], [role="status"], [data-sonner-toast], [role="dialog"]'))
    .map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim()).filter(Boolean))"""


class LeonardoError(RuntimeError):
    """A clip that was not made: quota_exceeded, login_required, leonardo_unavailable, content_refused, timeout."""

    def __init__(self, code: str, message: str, until: float | None = None):
        super().__init__(message)
        self.code = code
        self.until = until


def made_at(generation: str) -> Optional[float]:
    """When a generation was created, from its time-ordered id; None for any other kind of id."""
    try:
        u = uuid.UUID(generation)
    except ValueError:
        return None
    if u.version != 6:
        return None
    ticks = ((u.int >> 80) << 12) | ((u.int >> 64) & 0xFFF)     # 100 ns since 1582-10-15
    return ticks / 1e7 - 12219292800


def new_clip(clips: list, before: set, sent_at: float) -> Optional[str]:
    """The id of the clip made after `sent_at`. The feed loads late, so "not seen before" is not enough."""
    for generation, _name in clips:
        at = made_at(generation)
        if generation not in before and at is not None and at > sent_at - 30:
            return generation
    return None


class LeonardoPage:
    """One clip in an open Leonardo tab."""

    async def _js(self, ws, expr: str, timeout: float = 15.0):
        return await cdp.evaluate(ws, expr, timeout=timeout)

    async def _json(self, ws, expr: str):
        return json.loads(await self._js(ws, expr) or "null")

    async def _until(self, ws, js: str, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if await self._js(ws, js):
                return True
            await asyncio.sleep(0.4)
        return False

    async def open(self, ws, timeout: float = 45.0) -> dict:
        """Waits for the video page, closing the first-visit windows. Returns its state."""
        end = time.monotonic() + timeout
        state: dict = {}
        while time.monotonic() < end:
            closed = await self._js(ws, WINDOWS_JS)
            if closed:
                log.info("leonardo: closed the %s window", closed)
                await asyncio.sleep(1.5)
                if not (await self._json(ws, STATE_JS)).get("path", "").startswith("/generate"):
                    raise LeonardoError("leonardo_unavailable", "The video page was left after a first-visit window")
                continue
            state = await self._json(ws, STATE_JS) or {}
            if state.get("prompt") and state.get("balance") is not None and state.get("cost") is not None:
                return state
            if state.get("host") and (state["host"] != "app.leonardo.ai" or re.match(r"/(auth|login|sign)", state.get("path", ""))):
                raise LeonardoError("login_required", "Leonardo is signed out")
            await asyncio.sleep(0.5)
        raise LeonardoError("leonardo_unavailable", "The Leonardo video page did not load")

    async def attach(self, ws, path: str) -> None:
        """The first frame of the clip."""
        async def press(js: str, what: str, timeout: float = 10.0) -> None:
            if not await self._until(ws, js, timeout):
                raise LeonardoError("leonardo_unavailable", f"Leonardo has no {what}")
        # The menu opens on a real mouse press only
        at = await self._json(ws, """JSON.stringify((() => { const b = document.querySelector('button[aria-label="Add reference to generation"]');
            if (!b) return null; const r = b.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })())""")
        if not at:
            raise LeonardoError("leonardo_unavailable", "Leonardo has no reference button")
        await cdp.click_at(ws, *at)
        await press("""(() => { const b = Array.from(document.querySelectorAll('[role="dialog"] button, [role="menu"] [role="menuitem"]'))
            .find(x => /^Start frame/i.test((x.innerText || '').trim())); if (!b) return false; b.click(); return true; })()""", "start frame choice")
        # The field exists while the window still says "Loading", and a file given then is lost (measured
        # 2026-12-23); its "Confirm" button comes when it is ready
        await press("""!!document.querySelector('[role="dialog"] input[type="file"]') && Array.from(
            document.querySelectorAll('[role="dialog"] button')).some(x => (x.innerText || '').trim() === 'Confirm')""", "file field", 20)
        await asyncio.sleep(1)
        if not await cdp.set_file_input(ws, '[role="dialog"] input[type="file"]', [path]):
            raise LeonardoError("leonardo_unavailable", "Leonardo did not take the picture")
        end = time.monotonic() + 45
        while time.monotonic() < end:
            if await self._js(ws, """!document.querySelector('[role="dialog"] input[type="file"]')
                    && !!document.querySelector('button[aria-label^="Remove Start Frame"]')"""):
                return
            await self._js(ws, """(() => { const b = Array.from(document.querySelectorAll('[role="dialog"] button'))
                .find(x => (x.innerText || '').trim() === 'Confirm' && !x.disabled); if (b) b.click(); })()""")
            await asyncio.sleep(0.7)
        raise LeonardoError("leonardo_unavailable", "The start frame was not added")

    async def prepare(self, ws, aspect: str) -> None:
        """Drops what an earlier visit left (its frame must not get into this clip) and sets the format."""
        if not await self._until(ws, """(() => { const b = document.querySelectorAll('button[aria-label^="Remove Start Frame"]');
                b.forEach(x => x.click()); return !b.length; })()""", 10):
            raise LeonardoError("leonardo_unavailable", "An earlier start frame could not be removed")
        if not await self._until(ws, f"""(() => {{ const r = Array.from(document.querySelectorAll('[role="radio"]'))
                .find(x => (x.innerText || '').trim() === {json.dumps(aspect)}); if (!r) return false;
                if (r.getAttribute('aria-checked') === 'true') return true; r.click(); return false; }})()""", 10):
            raise LeonardoError("leonardo_unavailable", f"The format {aspect} could not be set")

    async def make(self, ws, prompt: str, image_path: Optional[str], aspect: str, timeout: float) -> tuple[bytes, dict]:
        end = time.monotonic() + timeout
        state = await self.open(ws)
        self._can_pay(state)
        await self.prepare(ws, aspect)
        if image_path:
            await self.attach(ws, image_path)
        await self._js(ws, f"(() => {{ const t = document.querySelector({json.dumps(PROMPT)}); t.focus(); t.select(); }})()")
        await cdp.insert_text(ws, prompt)
        if not state["private"]:
            await self._js(ws, f"document.querySelector({json.dumps(PRIVATE)})?.click()")
        if not await self._until(ws, """(() => { const b = document.querySelector('button[aria-label="Generate"]'); return !!b && !b.disabled; })()""", 10):
            raise LeonardoError("leonardo_unavailable", "The Generate button stayed off")
        if await self._js(ws, f"document.querySelector({json.dumps(PROMPT)}).value") != prompt:
            raise LeonardoError("leonardo_unavailable", "The description was not typed in whole")
        state = await self._json(ws, STATE_JS)      # the price may change with the start frame
        self._can_pay(state)
        if not state["private"]:
            raise LeonardoError("leonardo_unavailable", "The clip would be public")
        before = {g for g, _ in await self._json(ws, CLIPS_JS)}
        notices = set(await self._json(ws, NOTICES_JS))
        sent_at = time.time()
        # Once only: a second press would pay again
        await self._js(ws, """document.querySelector('button[aria-label="Generate"]').click()""")
        while time.monotonic() < end:
            generation = new_clip(await self._json(ws, CLIPS_JS), before, sent_at)
            if generation:
                break
            for text in await self._json(ws, NOTICES_JS):
                if text not in notices and REFUSED.search(text):
                    raise LeonardoError("content_refused", "Leonardo refused this description")
                if text not in notices and re.search(r"\b(failed|error|went wrong|not enough|insufficient)\b", text, re.I):
                    code = "quota_exceeded" if re.search(r"not enough|insufficient", text, re.I) else "leonardo_unavailable"
                    raise LeonardoError(code, f"Leonardo: {text[:120]}")
            await asyncio.sleep(1.0)
        else:
            raise LeonardoError("timeout", "The clip was not ready in time")
        data = await self.save(ws, generation)
        size = await self._json(ws, "JSON.stringify((document.body.innerText.match(/(\\d{3,4})×(\\d{3,4})/) || []).slice(1))")
        return data, {"seconds": clip_seconds(data) or SECONDS, "fps": 24, "size": "x".join(size) if size else None}

    @staticmethod
    def _can_pay(state: dict) -> None:
        cost, have = state.get("cost"), state.get("balance")
        if cost is None or have is None or cost > MAX_COST:
            raise LeonardoError("leonardo_unavailable", f"Unexpected price: {cost} of {have} tokens")
        if have < cost:
            raise LeonardoError("quota_exceeded", f"{have} tokens left, a clip costs {cost}")

    async def save(self, ws, generation: str, timeout: float = 60.0) -> bytes:
        """The original file, saved with the card's own Download button into a folder of ours."""
        folder = tempfile.mkdtemp(prefix="leo-dl-", dir=cfg.ATTACHMENT_DIR or None)
        try:
            await cdp.call(ws, "Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": folder})
            press = f"""(() => {{ const v = Array.from(document.querySelectorAll('video')).find(x =>
                    (x.currentSrc || x.src || (x.querySelector('source') || {{}}).src || '').includes({json.dumps(generation)}));
                for (let e = v; e && e !== document.body; e = e.parentElement) {{
                    const b = e.querySelector('button[aria-label="Download"]:not([disabled])'); if (b) {{ b.click(); return true; }} }}
                return false; }})()"""
            if not await self._until(ws, press, 10):
                raise LeonardoError("leonardo_unavailable", "The clip has no Download button")
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                done = [f for f in os.listdir(folder) if f.endswith(".mp4")]
                if done:
                    with open(os.path.join(folder, done[0]), "rb") as f:
                        data = f.read()
                    if data[4:8] == b"ftyp":
                        return data
                await asyncio.sleep(0.5)
            raise LeonardoError("leonardo_unavailable", "The download did not finish")
        finally:
            try:
                await cdp.call(ws, "Page.setDownloadBehavior", {"behavior": "default"})
            except Exception:
                pass
            shutil.rmtree(folder, ignore_errors=True)


def _open_tab(port: int, url: str) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(url, safe=':/?=&')}", method="PUT")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def _close_tab(port: int, tab_id: str) -> None:
    urllib.request.urlopen(f"http://127.0.0.1:{port}/json/close/{tab_id}", timeout=5).read()


async def reserve_clip(port: int, prompt: str, *, image_path: Optional[str] = None, aspect: str = "16:9",
                       timeout: float = 300.0) -> tuple[bytes, dict]:
    """One clip in a tab opened for it and closed after it. Raises LeonardoError."""
    loop = asyncio.get_running_loop()
    prompt = " ".join(prompt.split())[:1500]
    tab = await loop.run_in_executor(None, _open_tab, port, PAGE)
    try:
        async with websockets.connect(tab["webSocketDebuggerUrl"], max_size=None) as ws:
            await cdp.call(ws, "Page.bringToFront", timeout=5)
            return await LeonardoPage().make(ws, prompt, image_path, aspect, timeout)
    finally:
        try:
            await asyncio.shield(loop.run_in_executor(None, _close_tab, port, tab["id"]))
        except Exception as e:
            log.warning("leonardo: the tab was not closed port=%d: %s", port, e)
