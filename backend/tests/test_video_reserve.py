"""The reserve account behind Flow (cluster/server.py _reserve_clip): the owner's clips only, after Flow only."""
import asyncio
import base64
import time
from types import SimpleNamespace

import pytest

from cluster import adapters, server, video_post
from cluster import settings as cfg
from cluster.adapters.flow_adapter import FlowError

from .test_flow_video import MP4, _app_with, _FakeFlow, _post, _Worker

PORT = 19890
CLIP = b"\x00\x00\x00\x18ftypisom" + b"\x07" * 64
ASK = {"prompt": "a red boat", "reserve": True}


class LeonardoError(RuntimeError):
    def __init__(self, code, message, until=None):
        super().__init__(message)
        self.code, self.until = code, until


@pytest.fixture
def reserve(monkeypatch):
    fake = SimpleNamespace(calls=[], error=None, during=None, LeonardoError=LeonardoError)

    async def reserve_clip(port, prompt, image_path=None, aspect="16:9", timeout=300.0):
        first = None
        if image_path:
            with open(image_path, "rb") as f:
                first = f.read(8)
        fake.calls.append({"port": port, "prompt": prompt, "aspect": aspect, "image": first})
        if fake.during:
            await fake.during()
        if fake.error:
            raise fake.error
        return CLIP, {"seconds": 6.6, "size": "1344x768"}

    fake.reserve_clip = reserve_clip
    monkeypatch.setattr(adapters, "leonardo_adapter", fake, raising=False)
    monkeypatch.setattr(cfg, "API_KEY", "")
    monkeypatch.setattr(server.app.state, "balancer", getattr(server.app.state, "balancer", None), raising=False)
    monkeypatch.setattr(cfg, "LEONARDO_PORT", PORT)
    monkeypatch.setattr(server, "_reserve_rest_until", 0.0)
    monkeypatch.setattr(server, "_PRO_RESTS", {})
    monkeypatch.setattr(cfg, "DREAMINA_FILE", "")
    monkeypatch.setattr(video_post, "ffmpeg_path", lambda: "/bin/true")
    return fake


def _flow(code="quota_exceeded", port=19891, **kw):
    return _Worker(port, f"flow-{port}", "flow", "ws://unused", _FakeFlow(error=FlowError(code, "no"), **kw))


def _clip(r):
    return base64.b64decode(r.json()["data"][0]["b64_mp4"])


@pytest.mark.parametrize("code", sorted(server._RESERVE_AFTER))
def test_the_reserve_draws_what_flow_could_not(reserve, code):
    tab = _flow(code)
    r = _post([tab], {**ASK, "size": "720x1280", "image": "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()})
    assert r.status_code == 200 and _clip(r) == CLIP
    assert len(tab.adapter.calls) == 1
    assert reserve.calls == [{"port": PORT, "prompt": "a red boat", "aspect": "9:16", "image": b"\x89PNG\r\n\x1a\n"}]
    item = r.json()["data"][0]
    assert (item["seconds"], item["size"], r.json()["model"]) == (7, "1344x768", "flow")
    assert "leonardo" not in r.text.lower()


def test_no_flow_account_at_all(reserve):
    assert _clip(_post([], ASK)) == CLIP


def test_flow_is_always_asked_first(reserve):
    ok = _Worker(19892, "flow-ok", "flow", "ws://unused", _FakeFlow(result=MP4))
    assert _clip(_post([_flow(), ok], ASK)) == MP4
    assert reserve.calls == []


@pytest.mark.parametrize("body, port", [({"prompt": "x"}, PORT), ({"prompt": "x", "reserve": False}, PORT), (ASK, 0)])
def test_not_without_the_flag_or_the_account(reserve, monkeypatch, body, port):
    monkeypatch.setattr(cfg, "LEONARDO_PORT", port)
    r = _post([_flow()], body)
    assert r.status_code == 503 and r.json()["error"]["code"] == "server_busy"
    assert reserve.calls == []


def test_a_description_flow_refused_is_not_tried_elsewhere(reserve):
    r = _post([_flow("generation_failed")], ASK)
    assert r.status_code == 502 and r.json()["error"]["code"] == "generation_failed"
    assert reserve.calls == []


@pytest.mark.parametrize("error", [LeonardoError("content_refused", "no"), LeonardoError("timeout", "slow"), ValueError("bug")])
def test_a_failed_reserve_leaves_flows_own_error_and_is_not_retried(reserve, error):
    reserve.error = error
    r = _post([_flow()], ASK)
    assert r.status_code == 503 and r.json()["error"]["code"] == "server_busy"
    assert len(reserve.calls) == 1 and "leonardo" not in r.text.lower()
    assert server._reserve_rest_until == 0.0


@pytest.mark.parametrize("error, rest", [
    (lambda: LeonardoError("quota_exceeded", "x", until=time.time() + 5000), lambda: time.time() + 5000),
    (lambda: LeonardoError("quota_exceeded", "x"), lambda: server._next_utc_midnight()),
    (lambda: LeonardoError("login_required", "x"), lambda: time.time() + 1800)])
def test_it_rests_after_a_refusal(reserve, error, rest):
    reserve.error = error()         # made now, not when the file was collected: a full run takes over a minute
    _post([_flow()], ASK)
    assert abs(server._reserve_rest_until - rest()) < 30
    assert _post([_flow()], ASK).status_code == 503
    assert len(reserve.calls) == 1


def test_next_utc_midnight(monkeypatch):
    monkeypatch.setattr(server.time, "time", lambda: 86400 * 100 + 5)
    assert server._next_utc_midnight() == 86400 * 101 + 600


def test_one_clip_at_a_time(reserve):
    async def slow():
        await asyncio.sleep(0.3)
    reserve.during = slow

    async def run():
        async with _app_with([]) as client:
            return await asyncio.gather(*(client.post("/v1/videos/generations", json=ASK) for _ in range(2)))
    assert sorted(r.status_code for r in asyncio.run(run())) == [200, 503]
    assert len(reserve.calls) == 1 and not server._RESERVE_LOCK.locked()


def test_the_browsers_tabs_are_held_and_given_back(reserve):
    flow, chat = _flow("flow_unavailable", PORT), _Worker(PORT, "chat", "gemini", "ws://unused", SimpleNamespace())
    other = _Worker(PORT + 1, "other", "gemini", "ws://unused", SimpleNamespace())
    seen = []

    async def look():
        seen.append([w.lock.locked() for w in (flow, chat, other)])
    reserve.during = look
    assert _post([chat, flow, other], ASK).status_code == 200
    assert seen == [[True, True, False]]
    assert not any(w.lock.locked() for w in (flow, chat, other))


def test_not_while_a_flow_clip_runs_in_that_browser(reserve, monkeypatch):
    monkeypatch.setattr(cfg, "VIDEO_SIBLING_WAIT", 0.05)
    monkeypatch.setattr(cfg, "VIDEO_QUEUE_WAIT", 0)
    busy = _Worker(PORT, "flow-busy", "flow", "ws://unused", _FakeFlow(result=MP4))

    async def run():
        async with busy.lock, _app_with([busy]) as client:
            return await client.post("/v1/videos/generations", json=ASK)
    assert asyncio.run(run()).status_code == 503 and reserve.calls == []


def test_a_pro_clip_from_the_reserve_is_left_as_downloaded(reserve, monkeypatch):
    async def never(*a, **k):
        raise AssertionError("the reserve's clips are not processed")
    monkeypatch.setattr(video_post, "raise_fps", never)
    r = _post([_flow()], {**ASK, "model": "flow-pro"})
    assert r.status_code == 200 and _clip(r) == CLIP and r.json()["model"] == "flow-pro"
    assert r.json()["data"][0]["fps"] == 24


def test_the_chat_tab_gets_the_front_back(reserve, monkeypatch):
    fronted = []

    async def front(pool, port):
        fronted.append(port)
    monkeypatch.setattr(server, "_front_to_chat", front)
    reserve.error = LeonardoError("timeout", "slow")
    _post([], ASK)
    assert fronted == [PORT]
