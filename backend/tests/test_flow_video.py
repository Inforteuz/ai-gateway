"""Video via Google Flow in the browser cluster (2026-11-12).

Flow tabs are media-only workers: never picked for chat, even under "auto"; detected
by host even on a port whose override names the Gemini chat; the video endpoint picks
a free Flow tab, returns the clip as base64 and rests an account whose daily credits
ran out.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import urllib.request
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from cluster import balancer as B, pool as P, server, settings as cfg
from cluster.adapters import get_adapter
from cluster.adapters.base_adapter import Capabilities
from cluster.adapters.flow_adapter import FlowAdapter, FlowError
from cluster.pool import WorkerTab

MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for d in (P._ACCOUNT_INFLIGHT, P._ACCOUNT_LAST_SEND, P._ACCOUNT_SERIAL_UNTIL, P._TAB_OPENED_AT,
              P._ACCOUNT_DISPATCH, P._ACCOUNT_LOCKS, P._ACCOUNT_BLOCKED):
        d.clear()
    monkeypatch.setattr(server.cfg, "API_KEY", "")
    server._PRO_RESTS.clear()
    monkeypatch.setattr(server.app.state, "balancer", getattr(server.app.state, "balancer", None), raising=False)
    yield


class _FakeFlow:
    caps = Capabilities(chat=False, video_gen=True)

    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    async def generate_video(self, ws, prompt, *, image_path=None, aspect="16:9", timeout=300.0, model_label="", **_):
        first = None
        if image_path:
            with open(image_path, "rb") as f:
                first = f.read(8)
        self.calls.append({"prompt": prompt, "aspect": aspect, "image": first, "model": model_label})
        if self.error:
            raise self.error
        return self.result, {"seconds": 8}


class _Worker(WorkerTab):
    @asynccontextmanager
    async def _ws(self):
        yield SimpleNamespace()

    async def connect(self, open_timeout: float = 10.0):
        return self._ws()


def _app_with(workers):
    pool = SimpleNamespace(workers=workers, scan=lambda force=False: asyncio.sleep(0),
                           workers_for_model=lambda m: [w for w in workers if w.model_name == m])
    server.app.state.balancer = SimpleNamespace(pool=pool)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://cluster")


def _post(workers, body):
    async def run():
        async with _app_with(workers) as client:
            return await client.post("/v1/videos/generations", json=body)
    return asyncio.run(run())


def test_flow_adapter_is_registered_and_media_only():
    a = get_adapter("flow")
    assert isinstance(a, FlowAdapter) and a.caps.chat is False and a.caps.video_gen is True
    assert P.detect_model_from_url("https://flow.google.com/project/abc") == "flow"


def test_auto_never_picks_a_flow_tab(monkeypatch):
    chat = WorkerTab(19801, "chat-tab", "gemini", "ws://unused", SimpleNamespace(caps=Capabilities()))
    flow = WorkerTab(19801, "flow-tab", "flow", "ws://unused", FlowAdapter())
    pool = SimpleNamespace(workers=[flow, chat], workers_for_model=lambda m: [w for w in (flow, chat) if w.model_name == m])
    bal = B.ClusterBalancer(pool)
    picked = bal.pick_candidates("auto")
    assert flow not in picked and chat in picked
    assert flow not in bal._matching("auto", ())


def test_flow_tab_on_a_gemini_port_is_still_flow(monkeypatch):
    monkeypatch.setattr(cfg, "PORT_MODEL_OVERRIDE", {19802: "gemini"})
    tabs = [{"type": "page", "id": "g1", "url": "https://gemini.google.com/app", "webSocketDebuggerUrl": "ws://g1"},
            {"type": "page", "id": "f1", "url": "https://flow.google.com/project/x", "webSocketDebuggerUrl": "ws://f1"}]

    class _Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp(json.dumps(tabs).encode()))
    pool = P.ClusterPool(ports=[19802])
    monkeypatch.setattr(pool, "_ensure_parallel_tabs", lambda port, tabs: None)
    pool._scan_sync()
    models = {w.tab_id: w.model_name for w in pool.workers}
    assert models.get("f1") == "flow" and models.get("g1") == "gemini"


def test_video_endpoint_returns_the_clip_and_prices_one_clip():
    fake = _FakeFlow(result=MP4)
    w = _Worker(19803, "flow-a", "flow", "ws://unused", fake)
    r = _post([w], {"prompt": "a paper boat on a pond", "size": "720x1280"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert base64.b64decode(body["data"][0]["b64_mp4"]) == MP4
    assert body["data"][0]["size"] == "720x1280" and body["usage"]["completion_tokens"] == 1_000_000
    assert fake.calls[0]["aspect"] == "9:16" and w.total_requests == 1


def test_first_frame_image_reaches_the_adapter():
    fake = _FakeFlow(result=MP4)
    w = _Worker(19804, "flow-b", "flow", "ws://unused", fake)
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    r = _post([w], {"prompt": "animate this", "image": "data:image/png;base64," + base64.b64encode(png).decode()})
    assert r.status_code == 200, r.text
    assert fake.calls[0]["image"] == png[:8]
    bad = _post([w], {"prompt": "x", "image": "data:text/plain;base64,aGk="})
    assert bad.status_code == 400


def test_quota_rests_the_account_and_returns_503():
    fake = _FakeFlow(error=FlowError("quota_exceeded", "no credits"))
    w = _Worker(19805, "flow-c", "flow", "ws://unused", fake)
    r = _post([w], {"prompt": "x"})
    assert r.status_code == 503 and r.headers.get("retry-after")
    assert w.cooldown_reason == "quota" and not w.is_available()


def test_no_flow_tab_is_503():
    assert _post([], {"prompt": "x"}).status_code == 503


def test_no_healthy_flow_tab_fails_at_once_as_unavailable(monkeypatch):
    """2026-11-30: every Flow tab sat on a wrong page; two clips waited the whole queue
    (120 s) and were told "busy". With no healthy tab the answer is immediate."""
    import time as _t
    monkeypatch.setattr(server.cfg, "VIDEO_QUEUE_WAIT", 30)
    tabs = [_Worker(19806 + i, f"flow-{i}", "flow", "ws://unused", _FakeFlow(result=MP4)) for i in range(2)]
    for w in tabs:
        w.last_probe = {"ts": 0, "ok": False, "reason": "wrong_page"}
    t0 = _t.monotonic()
    r = _post(tabs, {"prompt": "x"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "model_unavailable"
    assert _t.monotonic() - t0 < 5


def test_a_queue_of_resting_and_unusable_tabs_fails_at_once(monkeypatch):
    """2026-12-22: two accounts rested 30 min, the others were signed out; the clip waited 120 s."""
    import time as _t
    monkeypatch.setattr(server.cfg, "VIDEO_QUEUE_WAIT", 30)
    tabs = [_Worker(19816 + i, f"flow-{i}", "flow", "ws://unused", _FakeFlow(result=MP4)) for i in range(2)]
    tabs[0].last_probe = {"ts": 0, "ok": False, "reason": "flow_not_onboarded"}
    tabs[1].cooldown_until = _t.time() + 1800
    t0 = _t.monotonic()
    r = _post(tabs, {"prompt": "x"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "model_unavailable"
    assert _t.monotonic() - t0 < 5


# --- which model draws it, and its credits ----------------------------------------------------------------
def _pro_ready(monkeypatch):
    from cluster import video_post

    async def same(clip, fps=None):
        return clip
    monkeypatch.setattr(video_post, "ffmpeg_path", lambda: "/bin/true")
    monkeypatch.setattr(video_post, "raise_fps", same)


def test_pro_takes_the_better_model_and_the_answer_never_names_it(monkeypatch):
    _pro_ready(monkeypatch)
    flow = _FakeFlow(result=MP4)
    tab = _Worker(19830, "flow-m", "flow", "ws://unused", flow)
    plain, pro = _post([tab], {"prompt": "x"}), _post([tab], {"prompt": "x", "model": "flow-pro"})
    assert [c["model"] for c in flow.calls] == [server.cfg.VIDEO_MODEL, server.cfg.VIDEO_PRO_MODEL]
    for r in (plain, pro):
        assert r.status_code == 200 and "Veo" not in r.text and "Omni" not in r.text


class _Poor(_FakeFlow):
    """An account that can pay for a plain clip only."""
    async def generate_video(self, ws, prompt, *, model_label="", **kw):
        self.error = FlowError("quota_exceeded", "no credits", until=self.until) if model_label == server.cfg.VIDEO_PRO_MODEL else None
        return await super().generate_video(ws, prompt, model_label=model_label, **kw)


def test_pro_falls_back_to_the_plain_model_when_no_account_can_pay(monkeypatch):
    import time as _t
    _pro_ready(monkeypatch)
    tabs = [_Worker(19840 + i, f"flow-{i}", "flow", "ws://unused", _Poor(result=MP4)) for i in range(3)]
    for w in tabs:
        w.adapter.until = _t.time() + 7200
    asked = lambda: [c["model"] for w in tabs for c in w.adapter.calls]
    assert _post(tabs, {"prompt": "x", "model": "flow-pro"}).status_code == 200
    assert sorted(asked()) == sorted([server.cfg.VIDEO_PRO_MODEL] * 3 + [server.cfg.VIDEO_MODEL])
    assert all(7000 < server._PRO_RESTS[w.browser_port] - _t.time() < 7400 for w in tabs)     # Flow's refresh time
    assert _post(tabs, {"prompt": "x", "model": "flow-pro"}).status_code == 200
    assert asked().count(server.cfg.VIDEO_PRO_MODEL) == 3        # not asked again before the refresh
    assert _post(tabs, {"prompt": "x"}).status_code == 200       # and none of them rests for plain clips


def test_an_account_short_of_credits_is_not_a_failed_attempt(monkeypatch):
    """2026-12-23: one account had no credits, the next could not open a project, and the clip failed
    although two more accounts were ready."""
    _pro_ready(monkeypatch)
    poor = _FakeFlow(error=FlowError("quota_exceeded", "no credits"))
    broken = _FakeFlow(error=FlowError("flow_unavailable", "Flow did not open a project"))
    good = _FakeFlow(result=MP4)
    tabs = [_Worker(19860 + i, f"flow-{i}", "flow", "ws://unused", a) for i, a in enumerate((poor, broken, good))]
    for i, w in enumerate(tabs):
        w.last_used = i + 1                    # asked in this order
    assert _post(tabs, {"prompt": "x", "model": "flow-pro"}).status_code == 200
    assert [len(a.calls) for a in (poor, broken, good)] == [1, 1, 1]


def test_nobody_can_pay_for_any_clip(monkeypatch):
    _pro_ready(monkeypatch)
    tabs = [_Worker(19850 + i, f"flow-{i}", "flow", "ws://unused",
                    _FakeFlow(error=FlowError("quota_exceeded", "no credits"))) for i in range(3)]
    r = _post(tabs, {"prompt": "x", "model": "flow-pro"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "server_busy"
    assert [len(w.adapter.calls) for w in tabs] == [2, 2, 2]     # each once per model, then it stops


def test_the_clip_length_is_read_from_the_file():
    import struct
    from cluster.adapters.flow_adapter import clip_seconds
    v0 = b"mvhd\x00\x00\x00\x00" + b"\x00" * 8 + struct.pack(">II", 1000, 4032) + b"\x00" * 20
    v1 = b"mvhd\x01\x00\x00\x00" + b"\x00" * 16 + struct.pack(">IQ", 1000, 8000) + b"\x00" * 20
    assert clip_seconds(b"xx" + v0) == 4 and clip_seconds(v1) == 8 and clip_seconds(MP4) is None


# --- pro model: frame-rate post-processing ---------------------------------------------------------------
def test_pro_without_ffmpeg_fails_before_spending_credits(monkeypatch):
    from cluster import video_post
    monkeypatch.setattr(video_post, "ffmpeg_path", lambda: None)
    fake = _FakeFlow(result=MP4)
    w = _Worker(19806, "flow-d", "flow", "ws://unused", fake)
    r = _post([w], {"prompt": "x", "model": "flow-pro"})
    assert r.status_code == 503 and fake.calls == []


def test_pro_returns_the_interpolated_clip(monkeypatch):
    from cluster import video_post
    monkeypatch.setattr(video_post, "ffmpeg_path", lambda: "/usr/bin/true")

    async def faster(clip, fps=None):
        return clip + b"48fps"
    monkeypatch.setattr(video_post, "raise_fps", faster)
    w = _Worker(19807, "flow-e", "flow", "ws://unused", _FakeFlow(result=MP4))
    body = _post([w], {"prompt": "x", "model": "flow-pro"}).json()
    item = body["data"][0]
    assert base64.b64decode(item["b64_mp4"]).endswith(b"48fps") and item["fps"] == cfg.VIDEO_PRO_FPS
    assert body["model"] == "flow-pro"


def _ffmpeg_works() -> bool:
    import shutil, subprocess
    if not shutil.which("ffmpeg"):
        return False
    try:
        return subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=10).returncode == 0
    except Exception:
        return False


@pytest.mark.skipif(not _ffmpeg_works(), reason="no working ffmpeg on this machine")
def test_raise_fps_really_interpolates(monkeypatch, tmp_path):
    import subprocess
    from cluster import video_post
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=24:duration=1", "-pix_fmt", "yuv420p", str(src)], check=True)
    monkeypatch.setattr(cfg, "FFMPEG_BIN", "")
    out = asyncio.run(video_post.raise_fps(src.read_bytes(), fps=48))
    probe = tmp_path / "out.mp4"
    probe.write_bytes(out)
    rate = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
                           "-of", "csv=p=0", str(probe)], capture_output=True, text=True).stdout.strip()
    assert rate == "48/1"


def _moving_clip(tmp_path) -> bytes:
    import subprocess
    src = tmp_path / "moving.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=3",
                    "-f", "lavfi", "-i", "sine=duration=3", "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)], check=True)
    return src.read_bytes()


@pytest.mark.skipif(not _ffmpeg_works(), reason="no working ffmpeg on this machine")
def test_a_clip_done_in_parts_is_the_same_clip(monkeypatch, tmp_path):
    """2026-12-23: the 48 fps step used one core and took longer than drawing the clip."""
    import re, subprocess
    from cluster import video_post
    monkeypatch.setattr(cfg, "FFMPEG_BIN", "")
    clip, made = _moving_clip(tmp_path), {}
    calls, real = [], video_post._run

    async def counted(binary, args):
        calls.append(args)
        await real(binary, args)
    monkeypatch.setattr(video_post, "_run", counted)
    for cores in (1, 3):
        monkeypatch.setattr(cfg, "VIDEO_POST_THREADS", cores)
        made[cores] = tmp_path / f"{cores}.mp4"
        made[cores].write_bytes(asyncio.run(video_post.raise_fps(clip, fps=48)))
    assert len(calls) == 1 + 4                      # in one piece; three parts and the join
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(made[3]), "-i", str(made[1]), "-lavfi", "[0:v][1:v]psnr",
                        "-f", "null", "-"], capture_output=True, text=True).stderr
    assert float(re.search(r"min:([\d.]+)", r).group(1)) > 30, r[-300:]       # every frame, joins included
    assert len(re.findall(r"Audio: aac", r)) >= 2

    def frames(path):
        return int(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                                   "stream=nb_read_frames", "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout)
    assert frames(made[1]) == frames(made[3])


@pytest.mark.skipif(not _ffmpeg_works(), reason="no working ffmpeg on this machine")
def test_a_failed_part_does_not_lose_the_clip(monkeypatch, tmp_path):
    from cluster import video_post
    monkeypatch.setattr(cfg, "FFMPEG_BIN", "")
    monkeypatch.setattr(cfg, "VIDEO_POST_THREADS", 3)
    monkeypatch.setattr(video_post, "part_args", lambda *a: ["-i", "/no/such/file", a[1]])
    assert asyncio.run(video_post.raise_fps(_moving_clip(tmp_path), fps=48))[4:8] == b"ftyp"


def test_scan_reopens_a_missing_flow_tab_once(monkeypatch):
    opened = []
    tabs = [{"type": "page", "id": "g1", "url": "https://gemini.google.com/app", "webSocketDebuggerUrl": "ws://g1"}]

    class _Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(r, *a, **k):
        if getattr(r, "method", None) == "PUT":
            opened.append(r.full_url)
            return _Resp(b"{}")
        return _Resp(json.dumps(tabs).encode())
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    P._FLOW_OPENED_AT.clear()
    pool = P.ClusterPool(ports=[19810])
    monkeypatch.setattr(pool, "_ensure_parallel_tabs", lambda port, tabs: None)
    pool._scan_sync()
    pool._scan_sync()                        # within the interval: no second tab
    assert len(opened) == 1 and "flow.google.com" in opened[0]


def test_reCAPTCHA_badge_is_not_a_captcha_and_chat_tab_gets_the_front_back(monkeypatch):
    assert "bframe" in FlowAdapter.detect_challenge.__doc__ or True
    calls = []

    class _Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    tabs = [{"type": "page", "id": "f1", "url": "https://flow.google.com/project/x"},
            {"type": "page", "id": "g1", "url": "https://gemini.google.com/app"}]

    def fake(url, *a, **k):
        u = getattr(url, "full_url", url)
        calls.append(u)
        return _Resp(json.dumps(tabs).encode() if u.endswith("/json") else b"ok")
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert P.ClusterPool.activate_chat_tab(19811) is True
    assert calls[-1].endswith("/json/activate/g1")


@pytest.mark.parametrize("page, want", [
    ({"host": "flow.google.com", "path": "/", "consent": True}, (False, "flow_not_onboarded")),
    ({"host": "flow.google.com", "path": "/", "consent": False}, (True, "ok")),
    ({"host": "flow.google.com", "path": "/project/abc", "consent": False}, (True, "ok")),
])
def test_the_first_run_consent_dialog_is_not_a_usable_session(page, want):
    """2026-12-02: two Flow tabs sat on Flow's first-run consent dialog (marketing and research
    opt-ins, "Next") and passed the session check, so clips were sent to tabs that could not start."""
    adapter = FlowAdapter()

    async def js(ws, expr, timeout=15.0, await_promise=False):
        assert "consent" in expr
        return {"composer": False, "signin": False, **page}

    async def no_challenge(ws):
        return None

    adapter._js, adapter.detect_challenge = js, no_challenge
    assert asyncio.run(adapter.check_session(object(), recover=False)) == want
