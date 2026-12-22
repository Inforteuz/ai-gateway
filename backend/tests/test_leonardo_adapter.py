"""The Leonardo reserve: one paid-by-tokens clip, sent once, private, in a tab that is always closed."""
from __future__ import annotations

import asyncio
import io
import json
import shutil
import subprocess

import pytest

from cluster import cdp
from cluster import pool as pool_mod
from cluster.adapters import leonardo_adapter as leo
from cluster.adapters.leonardo_adapter import LeonardoError, LeonardoPage

REAL = "1f1fe443-bdb1-6200-acc8-48a91c9f5738"      # a real id, made 2026-12-22 20:14:04 UTC
REAL_AT = 1797970444.064
MP4 = b"\0\0\0\x20ftypisom" + b"\0" * 40


def test_an_id_tells_when_the_clip_was_made():
    assert leo.made_at(REAL) == pytest.approx(REAL_AT, abs=0.01)
    assert leo.made_at("8ecf6014-d7e4-43fb-afca-bb9f68b0a6fa") is None      # a random id
    assert leo.made_at("nothing") is None


def test_an_old_clip_the_feed_loaded_late_is_not_taken_for_the_new_one():
    clips = [[REAL, "a.mp4"]]
    assert leo.new_clip(clips, set(), REAL_AT - 5) == REAL
    assert leo.new_clip(clips, {REAL}, REAL_AT - 5) is None
    assert leo.new_clip(clips, set(), REAL_AT + 3600) is None


def _windows(dialog: dict) -> list:
    script = f"""const pressed = []; const D = {json.dumps(dialog)};
        const d = {{innerText: D.text, querySelectorAll: () => D.buttons.map(n => ({{innerText: n, getAttribute: () => null, disabled: false, click: () => pressed.push(n)}})),
                    querySelector: () => D.checkbox ? {{click: () => pressed.push('checkbox')}} : null}};
        globalThis.document = {{querySelectorAll: () => [d]}};
        const r = {leo.WINDOWS_JS}; console.log(JSON.stringify([r, pressed]));"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("text, buttons, checkbox, expected", [
    ("Welcome to Leonardo.ai ... Send me updates ... you agree to Leonardo.Ai's Terms of Service", ["Continue"], True, ["welcome", ["Continue"]]),
    ("What brings you to Leonardo today?", ["Skip", "Get started"], False, ["survey", ["Skip"]]),
    ("Start here Type a prompt above", ["Close"], False, ["tip", ["Close"]]),
    ("Our terms have changed. I agree to the new Terms of Service", ["Continue", "Close"], True, ["", []]),
    ("Buy more tokens", ["Continue", "Skip", "Close"], False, ["", []])])
def test_only_the_known_windows_are_answered(text, buttons, checkbox, expected):
    assert _windows({"text": text, "buttons": buttons, "checkbox": checkbox}) == expected


class _Page(LeonardoPage):
    """The video page: what it shows, and what was pressed."""

    def __init__(self, *, balance=150, cost=90, private=True, privacy_works=True, notice=None, clip=True, typed=None, host="app.leonardo.ai", stuck=""):
        self.state = {"host": host, "path": "/generate", "prompt": host == "app.leonardo.ai", "balance": balance, "cost": cost, "ready": True, "private": private}
        self.privacy_works, self.notice, self.clip, self.typed = privacy_works, notice, clip, typed
        self.sent, self.attached, self.stuck = 0, None, stuck

    async def _js(self, ws, expr, timeout=15.0):
        if expr == leo.WINDOWS_JS:
            return ""
        if expr == leo.STATE_JS:
            return json.dumps(self.state)
        if expr == leo.CLIPS_JS:
            return json.dumps([[REAL, "a.mp4"]] if self.sent and self.clip else [])
        if expr == leo.NOTICES_JS:
            return json.dumps(["You are on a free plan"] + ([self.notice] if self.sent and self.notice else []))
        if expr.endswith(".value"):
            return self.typed if self.typed is not None else ws.text
        if self.stuck and self.stuck in expr and "return" in expr:
            return False
        if "Private Mode" in expr and "click" in expr:
            self.state["private"] = self.privacy_works
        elif expr == """document.querySelector('button[aria-label="Generate"]').click()""":
            self.sent += 1
        elif "match(" in expr:
            return '["1344","768"]'
        return True

    async def attach(self, ws, path):
        self.attached = path

    async def save(self, ws, generation, timeout=60.0):
        assert generation == REAL
        return MP4


class _Ws:
    text = ""


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    async def insert_text(ws, text):
        ws.text = text

    async def nap(_s, _real=asyncio.sleep):
        await _real(0)
    monkeypatch.setattr(cdp, "insert_text", insert_text)
    monkeypatch.setattr(leo.asyncio, "sleep", nap)
    monkeypatch.setattr(leo.time, "time", lambda: REAL_AT - 5)


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch):
    real = LeonardoPage._until
    monkeypatch.setattr(LeonardoPage, "_until", lambda self, ws, js, timeout: real(self, ws, js, min(timeout, 0.2)))


def _make(page, image=None, timeout=5.0):
    return asyncio.run(page.make(_Ws(), "a red house", image, "9:16", timeout))


def test_a_clip_is_sent_once_with_its_first_frame():
    page = _Page()
    data, meta = _make(page, "/x/frame.png")
    assert data == MP4 and page.sent == 1 and page.attached == "/x/frame.png"
    assert meta["size"] == "1344x768" and "eonardo" not in json.dumps(meta)


@pytest.mark.parametrize("page, code", [
    (_Page(balance=60), "quota_exceeded"),
    (_Page(balance=9000, cost=400), "leonardo_unavailable"),
    (_Page(private=False, privacy_works=False), "leonardo_unavailable"),
    (_Page(typed="a red"), "leonardo_unavailable"),
    (_Page(stuck="Remove Start Frame"), "leonardo_unavailable"),
    (_Page(stuck="9:16"), "leonardo_unavailable"),
    (_Page(host="accounts.google.com"), "login_required")])
def test_nothing_is_paid_when_something_is_off(page, code):
    with pytest.raises(LeonardoError) as e:
        _make(page)
    assert e.value.code == code and page.sent == 0


def test_private_mode_is_switched_on_first():
    page = _Page(private=False)
    _make(page)
    assert page.sent == 1 and page.state["private"]


@pytest.mark.parametrize("notice, code", [("This prompt may violate our content policy", "content_refused"),
                                          ("Generation failed. Something went wrong", "leonardo_unavailable"),
                                          ("Not enough tokens", "quota_exceeded")])
def test_a_refusal_is_told_and_not_sent_again(notice, code):
    page = _Page(notice=notice, clip=False)
    with pytest.raises(LeonardoError) as e:
        _make(page)
    assert e.value.code == code and page.sent == 1


def test_a_clip_that_never_comes_ends_in_time():
    page = _Page(clip=False)
    with pytest.raises(LeonardoError) as e:
        _make(page, timeout=0.3)
    assert e.value.code == "timeout" and page.sent == 1


@pytest.mark.parametrize("fails", [False, True])
def test_the_tab_is_always_closed(monkeypatch, fails):
    did = []

    class Socket:
        async def __aenter__(self):
            return _Ws()

        async def __aexit__(self, *exc):
            return False

    async def make(self, ws, prompt, image, aspect, timeout):
        did.append((prompt, aspect))
        if fails:
            raise LeonardoError("timeout", "x")
        return MP4, {}

    async def call(ws, method, params=None, timeout=20.0):
        return {}
    monkeypatch.setattr(leo, "_open_tab", lambda port, url: did.append((port, url)) or {"id": "T1", "webSocketDebuggerUrl": "ws://x"})
    monkeypatch.setattr(leo, "_close_tab", lambda port, tab: did.append(("closed", port, tab)))
    monkeypatch.setattr(leo.websockets, "connect", lambda url, max_size=None: Socket())
    monkeypatch.setattr(LeonardoPage, "make", make)
    monkeypatch.setattr(cdp, "call", call)
    run = leo.reserve_clip(9999, " a\n red  house ", aspect="9:16")
    if fails:
        with pytest.raises(LeonardoError):
            asyncio.run(run)
    else:
        assert asyncio.run(run) == (MP4, {})
    assert did[0][0] == 9999 and did[0][1] == leo.PAGE
    assert did[1:] == [("a red house", "9:16"), ("closed", 9999, "T1")]


def test_its_tab_is_never_a_chat_tab(monkeypatch):
    """A port override names the browser's chat site; the reserve's tab must neither get chats nor the front."""
    assert pool_mod.detect_model_from_url("https://app.leonardo.ai/generate?model=x") == "leonardo"
    tabs = [{"id": "L", "type": "page", "url": "https://app.leonardo.ai/generate"},
            {"id": "F", "type": "page", "url": "https://flow.google.com/"},
            {"id": "G", "type": "page", "url": "https://gemini.google.com/app"}]
    asked = []

    def urlopen(url, timeout=None):
        asked.append(url)
        return io.BytesIO(json.dumps(tabs).encode())
    monkeypatch.setattr(pool_mod.urllib.request, "urlopen", urlopen)
    assert pool_mod.ClusterPool.activate_chat_tab(9999) and asked[-1].endswith("/json/activate/G")


@pytest.mark.parametrize("text, port", [("9224\n", 9224), ("", 0), ("off", 0), (None, 0)])
def test_the_port_may_come_from_a_file(tmp_path, text, port):
    from cluster import settings
    path = tmp_path / "port"
    if text is not None:
        path.write_text(text)
    assert settings._port_from_file(str(path)) == port
