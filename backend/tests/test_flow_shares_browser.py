"""A Flow tab shares its browser with the account's chat tab (2026-12-03).

Flow takes the front of the browser to send a prompt and to save a clip; a chat answer running
in the other tab then stalls in the back. A Gemini request on port 9222 waited 87 s while a clip
was made there and ended up on another model. While a clip is made, the chat tab of that
browser takes no requests, and a clip prefers a browser whose chat tab is idle.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from cluster import pool as P, server
from cluster.adapters.base_adapter import Capabilities
from cluster.pool import WorkerTab

MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for d in (P._ACCOUNT_INFLIGHT, P._ACCOUNT_LAST_SEND, P._ACCOUNT_SERIAL_UNTIL, P._TAB_OPENED_AT,
              P._ACCOUNT_DISPATCH, P._ACCOUNT_LOCKS, P._ACCOUNT_BLOCKED):
        d.clear()
    monkeypatch.setattr(server.cfg, "API_KEY", "")
    monkeypatch.setattr(server.cfg, "VIDEO_SIBLING_WAIT", 2)
    yield


class _Flow:
    caps = Capabilities(chat=False, video_gen=True)

    def __init__(self, chat_tab=None):
        self.chat_tab, self.chat_locked_during = chat_tab, None

    async def generate_video(self, ws, prompt, **_):
        if self.chat_tab is not None:
            self.chat_locked_during = self.chat_tab.lock.locked()
        return MP4, {"seconds": 8}


class _Chat:
    caps = Capabilities(chat=True)


class _Worker(WorkerTab):
    @asynccontextmanager
    async def _ws(self):
        yield SimpleNamespace()

    async def connect(self, open_timeout: float = 10.0):
        return self._ws()


def _client(workers):
    pool = SimpleNamespace(workers=workers, scan=lambda force=False: asyncio.sleep(0),
                           workers_for_model=lambda m: [w for w in workers if w.model_name == m])
    server.app.state.balancer = SimpleNamespace(pool=pool)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://cluster")


def test_the_chat_tab_of_the_browser_takes_no_requests_during_a_clip():
    chat = _Worker(19901, "gem-a", "gemini", "ws://unused", _Chat())
    other_chat = _Worker(19902, "gem-b", "gemini", "ws://unused", _Chat())
    flow = _Worker(19901, "flow-a", "flow", "ws://unused", _Flow(chat))

    async def run():
        async with _client([chat, other_chat, flow]) as client:
            r = await client.post("/v1/videos/generations", json={"prompt": "a kite"})
        return r

    r = asyncio.run(run())
    assert r.status_code == 200, r.text
    assert flow.adapter.chat_locked_during is True          # held while the clip was made
    assert not chat.lock.locked() and not other_chat.lock.locked()   # and given back


def test_a_clip_waits_for_the_running_chat_answer_first():
    chat = _Worker(19903, "gem-c", "gemini", "ws://unused", _Chat())
    flow = _Worker(19903, "flow-c", "flow", "ws://unused", _Flow(chat))
    order = []

    async def run():
        async def answer():
            async with chat.lock:
                order.append("chat start")
                await asyncio.sleep(0.3)
                order.append("chat end")

        task = asyncio.create_task(answer())
        await asyncio.sleep(0.05)
        async with _client([chat, flow]) as client:
            r = await client.post("/v1/videos/generations", json={"prompt": "a kite"})
        order.append("clip done")
        await task
        return r

    assert asyncio.run(run()).status_code == 200
    assert order == ["chat start", "chat end", "clip done"]


def test_a_clip_prefers_a_browser_whose_chat_tab_is_idle():
    busy_chat = _Worker(19904, "gem-d", "gemini", "ws://unused", _Chat())
    idle_chat = _Worker(19905, "gem-e", "gemini", "ws://unused", _Chat())
    flow_busy = _Worker(19904, "flow-d", "flow", "ws://unused", _Flow())
    flow_idle = _Worker(19905, "flow-e", "flow", "ws://unused", _Flow())
    flow_busy.last_used, flow_idle.last_used = 0.0, 1.0      # without the rule flow_busy would win

    async def run():
        await busy_chat.lock.acquire()
        try:
            async with _client([busy_chat, idle_chat, flow_busy, flow_idle]) as client:
                return await client.post("/v1/videos/generations", json={"prompt": "a kite"})
        finally:
            busy_chat.lock.release()

    assert asyncio.run(run()).status_code == 200
    assert flow_idle.total_requests == 1 and flow_busy.total_requests == 0


def test_a_stuck_chat_tab_does_not_stop_the_clip():
    chat = _Worker(19906, "gem-f", "gemini", "ws://unused", _Chat())
    flow = _Worker(19906, "flow-f", "flow", "ws://unused", _Flow(chat))

    async def run():
        await chat.lock.acquire()               # never released during the clip
        try:
            async with _client([chat, flow]) as client:
                return await client.post("/v1/videos/generations", json={"prompt": "a kite"})
        finally:
            chat.lock.release()

    assert asyncio.run(run()).status_code == 200
