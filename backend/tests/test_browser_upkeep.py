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


# --- the tab must be in front --------------------------------------------------------------------

def _front(monkeypatch, states):
    calls = []

    async def evaluate(ws, js, timeout=20.0, await_promise=False):
        return states.pop(0) if len(states) > 1 else states[0]

    async def call(ws, method, params=None, timeout=20.0):
        calls.append(method)

    monkeypatch.setattr(ba.cdp, "evaluate", evaluate)
    monkeypatch.setattr(ba.cdp, "call", call)
    return calls


def test_a_covered_gemini_tab_is_brought_to_the_front(monkeypatch):
    calls = _front(monkeypatch, ["hidden", True])
    assert asyncio.run(GeminiAdapter().ensure_front(None)) is True
    assert calls == ["Page.bringToFront"]


def test_a_visible_tab_and_other_providers_are_left_alone(monkeypatch):
    calls = _front(monkeypatch, ["visible"])
    assert asyncio.run(GeminiAdapter().ensure_front(None)) is True
    assert asyncio.run(va.VeniceAdapter().ensure_front(None)) is True      # two Qwen tabs would fight over it
    assert calls == []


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
