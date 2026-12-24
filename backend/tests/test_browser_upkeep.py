"""Audit 2026-12-24: hidden tabs, stale pages and pages that burn CPU are put right by themselves."""
import asyncio
import shutil
import subprocess
import json
import types

import pytest

from cluster import cpu_guard as cg
from cluster import pool as pool_mod
from cluster.adapters import base_adapter as ba
from cluster.adapters import gemini_adapter as ga
from cluster.adapters import venice_adapter as va
from cluster.adapters.gemini_adapter import GeminiAdapter


# --- a covered tab must still draw and take clicks ------------------------------------------------

@pytest.mark.parametrize("supported", [True, False])
def test_every_connection_makes_its_tab_act_as_the_visible_one(monkeypatch, supported):
    calls = []

    async def connect(url, **kw):
        return "ws:" + url

    async def call(ws, method, params=None, timeout=20.0):
        calls.append((ws, method, params))
        if not supported:
            raise RuntimeError("not implemented")

    monkeypatch.setattr(pool_mod.websockets, "connect", connect)
    monkeypatch.setattr(pool_mod.cdp, "call", call)
    assert asyncio.run(pool_mod._open_tab("tab", 5)) == "ws:tab"       # optional: never fails a request
    assert calls == [("ws:tab", "Emulation.setFocusEmulationEnabled", {"enabled": True})]


@pytest.mark.parametrize("text,clean", [
    ("Here:\nPython\n```python\nprint(1)\n```\ndone", "Here:\n```python\nprint(1)\n```\ndone"),
    ("```python\nprint(1)\n```", "```python\nprint(1)\n```"),
    ("Use Go\n```python\nprint(1)\n```", "Use Go\n```python\nprint(1)\n```"),
    ("```sh\nif x\nfi\n```\nbash\n```bash\nls\n```", "```sh\nif x\nfi\n```\n```bash\nls\n```"),
])
def test_the_header_above_a_code_block_is_not_part_of_the_answer(text, clean):
    assert ba.drop_code_headers(text) == clean


# --- Gemini: a page that takes the text and drops it ----------------------------------------------

@pytest.mark.parametrize("kept", [True, False])
def test_a_message_dropped_by_the_page_does_not_wait_for_an_answer(monkeypatch, kept):
    from cluster.adapters import gemini_adapter as ga
    adapter, loads = ga.GeminiAdapter(), []

    async def typed(ws, text):
        return True

    async def goto(ws, url, **kw):
        loads.append(url)

    async def evaluate(ws, js, **kw):
        return kept

    monkeypatch.setattr(adapter, "_type_and_send", typed)
    monkeypatch.setattr(adapter, "goto", goto)
    monkeypatch.setattr(ga.cdp, "evaluate", evaluate)
    monkeypatch.setattr(ga.GeminiAdapter, "QUESTION_WAIT", 0.0)
    if kept:
        assert asyncio.run(adapter.send_prompt(None, "hello")) is True
        assert loads == []
    else:
        with pytest.raises(RuntimeError, match="dropped"):
            asyncio.run(adapter.send_prompt(None, "hello"))
        assert loads == [ga.GEMINI_HOME]          # the next request finds a fresh page


# --- a daily limit that keeps the send button disabled --------------------------------------------

@pytest.mark.parametrize("limited", [True, False])
def test_a_refused_send_rests_an_account_whose_daily_limit_is_used_up(monkeypatch, limited):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from cluster import runmeta
    sends = []

    @asynccontextmanager
    async def connection():
        yield object()

    async def connect(open_timeout=5):
        return connection()

    async def yes(*a, **k):
        return True

    async def no_op(*a, **k):
        pass

    async def send(ws, text):
        sends.append(text)
        return False

    async def notice(ws, timeout=4.0):
        return {"kind": "limit", "text": "Daily limit reached", "reset_at": None} if limited else None

    monkeypatch.setattr(pool_mod.asyncio, "sleep", no_op)
    adapter = SimpleNamespace(wait_for_input=no_op, select_variant=no_op, set_effort=no_op,
                              dismiss_overlays=no_op, clear_attachments=no_op, clear_composer_text=no_op,
                              send_prompt=send, detect_challenge=no_op, page_notice=notice)
    w = pool_mod.WorkerTab(19881, "daily", "venice", "ws://unused", adapter)
    pool_mod._ACCOUNT_BLOCKED.pop(w.account_key, None)
    w.connect, w._reuse_clean_chat, w._lookup_ws_url = connect, yes, lambda: w.ws_url

    async def run():
        runmeta.start()
        await w._run_once("hi", 30)

    try:
        with pytest.raises(RuntimeError, match="quota" if limited else "could not type"):
            asyncio.run(run())
        assert len(sends) == (1 if limited else 2)
        assert (w.needs_attention == "quota") is limited
    finally:
        pool_mod._ACCOUNT_BLOCKED.pop(w.account_key, None)


# --- a picture the page may not read (another domain, no CORS) -------------------------------------

@pytest.mark.parametrize("mime,url,ok", [("image/webp", "https://x.example/a", True),
                                         ("text/html", "https://x.example/a", False),
                                         ("image/png", "http://x.example/a", False)])
def test_a_picture_is_loaded_by_the_browser_itself(monkeypatch, mime, url, ok):
    import base64
    from cluster import cdp
    parts, closed = [b"RIFF", b"data"], []

    async def call(ws, method, params=None, timeout=20.0):
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "f"}}}
        if method == "Network.loadNetworkResource":
            assert params["url"] == url and params["frameId"] == "f"
            return {"resource": {"success": True, "stream": "h", "headers": {"Content-Type": mime}}}
        if method == "IO.close":
            closed.append(params["handle"])
            return {}
        return {"data": base64.b64encode(parts.pop(0)).decode(), "base64Encoded": True, "eof": not parts}

    monkeypatch.setattr(cdp, "call", call)
    got = asyncio.run(cdp.load_resource(None, url))
    assert got == (("image/webp", base64.b64encode(b"RIFFdata").decode()) if ok else None)
    assert closed == (["h"] if url.startswith("https") else [])


# --- a page that still shows a conversation -------------------------------------------------------

def _dirty_worker(monkeypatch, answers):
    done = []

    async def verify(ws):
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def goto(ws, url):
        done.append("load")

    async def wait_for_input(ws, timeout=10):
        return True

    async def reset_chat(ws):
        done.append("reset")

    monkeypatch.setattr(pool_mod.cfg, "CLEAN_CHAT_WAIT", 0)
    adapter = types.SimpleNamespace(verify_clean_chat=verify, goto=goto, wait_for_input=wait_for_input, reset_chat=reset_chat)
    return types.SimpleNamespace(adapter=adapter, model_name="chatgpt"), done


@pytest.mark.parametrize("answers,done", [([True], []), ([False, True], ["load", "reset"])])
def test_a_slow_page_gets_one_fresh_load(monkeypatch, answers, done):
    worker, seen = _dirty_worker(monkeypatch, answers)
    asyncio.run(pool_mod.WorkerTab._require_clean_chat(worker, None))
    assert seen == done


def test_a_page_that_stays_dirty_never_gets_the_prompt(monkeypatch):
    worker, seen = _dirty_worker(monkeypatch, [False])
    with pytest.raises(RuntimeError, match="isolation"):
        asyncio.run(pool_mod.WorkerTab._require_clean_chat(worker, None))
    assert seen == ["load", "reset"]


# --- Gemini: the second page layout ---------------------------------------------------------------

def test_gemini_selectors_know_both_layouts():
    for selector, old, new in ((ga.GEMINI_INPUT, "div.ql-editor", '[data-test-id="prompt-input"]'),
                               (ga.GEMINI_SEND, "button.send-button", '[data-test-id="send-button"]'),
                               (ga.GEMINI_ANSWER, "model-response", '[data-test-id="model-response"]'),
                               (ga.GEMINI_QUESTION, "user-query", '[data-test-id="user-query"]'),
                               (ga._TEMP_STATE_JS, "is-temporary-chat", "temporary-chat-zero-state")):
        assert old in selector and new in selector


@pytest.mark.parametrize("method", ["read_response", "verify_clean_chat"])
def test_gemini_scripts_have_no_placeholder_left(monkeypatch, method):
    seen = []

    async def evaluate(ws, js, timeout=20.0, await_promise=False):
        seen.append(js)
        return {"answer": "ok", "generating": False} if method == "read_response" else True

    monkeypatch.setattr(ga.cdp, "evaluate", evaluate)
    monkeypatch.setattr(ba.cdp, "evaluate", evaluate)
    asyncio.run(getattr(GeminiAdapter(), method)(None))
    assert seen and all(mark not in js for js in seen for mark in ("__ANSWER__", "__TURNS__", "__INPUT__", "__STOP__", "__READ__"))
    node = shutil.which("node")
    if node:
        for js in set(seen):
            subprocess.run([node, "-e", f"new Function({json.dumps('return ' + js)})"], check=True, capture_output=True, timeout=20)


# --- Venice: decorative canvases ------------------------------------------------------------------

def test_venice_decoration_stops_and_other_frames_go_on():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = r"""
const assert = require('node:assert/strict'), vm = require('node:vm');
const source = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
class Canvas { constructor(hidden, chat) { this.hidden = hidden; this.chat = chat; }
  getAttribute() { return this.hidden ? 'true' : null; } closest() { return this.chat; } }
class Ctx { constructor(canvas) { this.canvas = canvas; this.drawn = 0; } }
for (const n of ['clearRect','fillRect','strokeRect','fill','stroke','drawImage','putImageData','fillText'])
  Ctx.prototype[n] = function () { this.drawn++; };
let queue = [];
const window = { CanvasRenderingContext2D: Ctx, HTMLCanvasElement: Canvas, requestAnimationFrame: cb => queue.push(cb) };
const page = { window, HTMLVideoElement: class {}, URL, WeakSet, location: { href: 'https://venice.ai/' },
  document: { querySelectorAll: () => [], addEventListener() {}, createElement: () => ({}), head: { appendChild() {} } } };
vm.runInNewContext(source, page); vm.runInNewContext(source, page);
const loop = ctx => { let n = 0; const tick = () => { n++; ctx.fillRect(); window.requestAnimationFrame(tick); };
  window.requestAnimationFrame(tick); return () => n; };
const decor = new Ctx(new Canvas(true, false)), chart = new Ctx(new Canvas(false, false)), inChat = new Ctx(new Canvas(true, true));
const a = loop(decor), b = loop(chart), c = loop(inChat);
for (let i = 0; i < 5; i++) { const q = queue; queue = []; q.forEach(f => f(i)); }
assert.deepEqual([a(), b(), c()], [1, 5, 5]);
assert.deepEqual([decor.drawn, chart.drawn, inChat.drawn], [0, 5, 5]);
"""
    done = subprocess.run([node, "-e", script], input=json.dumps(va.QUIET_BACKGROUND_JS), text=True, capture_output=True, timeout=20)
    assert done.returncode == 0, done.stderr


# --- a page that burns CPU while idle -------------------------------------------------------------

class Tab:
    def __init__(self, port, last_used=0.0):
        self.browser_port, self.model_name, self.last_used = port, "venice", last_used
        self.lock = asyncio.Lock()


@pytest.fixture
def guard(monkeypatch):
    cg._states.clear()
    monkeypatch.setattr(cg, "SAMPLES", 3)
    ticks, reloaded = {"n": 0}, []

    async def reload_tabs(workers):
        reloaded.append(workers[0].browser_port)
        return len(workers)

    monkeypatch.setattr(cg, "read_ticks", lambda proc=None: {8: {100: ticks["n"]}})
    monkeypatch.setattr(cg, "_reload_tabs", reload_tabs)

    def cycles(tab, count, percent, start=1_000_000.0):
        async def go():
            pool = types.SimpleNamespace(ports=[9230], workers=[tab])
            for i in range(count):
                ticks["n"] += int(percent / 100 * 60 * cg._TICKS)
                await cg.run_once(pool, set(), now=start + 60 * i)
        asyncio.run(go())
    yield cycles, reloaded
    cg._states.clear()


def test_an_idle_page_that_burns_cpu_is_reloaded_a_few_times_a_day(guard):
    cycles, reloaded = guard
    cycles(Tab(9230), 4, 95)                 # the first sample only starts the count
    assert reloaded == [9230]
    cycles(Tab(9230), 40, 95, start=1_001_000.0)
    assert len(reloaded) == cg.MAX_PER_DAY


@pytest.mark.parametrize("last_used,percent", [(0.0, 20), (1_000_150.0, 95)])
def test_a_quiet_or_working_browser_is_never_reloaded(guard, last_used, percent):
    cycles, reloaded = guard
    cycles(Tab(9230, last_used), 5, percent)
    assert reloaded == []
