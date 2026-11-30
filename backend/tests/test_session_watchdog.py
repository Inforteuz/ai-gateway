"""Session watchdog: a stuck probe must not stall the sweep, and Flow tabs left on
Chrome's error page come back by themselves (incident of 2026-11-30)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from cluster import pool as P, settings as cfg
from cluster.adapters.flow_adapter import FLOW_HOME, FlowAdapter
from cluster.pool import WorkerTab


class _Worker(WorkerTab):
    @asynccontextmanager
    async def _ws(self):
        yield SimpleNamespace()

    async def connect(self, open_timeout: float = 10.0):
        return self._ws()


def _flow_with_pages(monkeypatch, pages):
    """A FlowAdapter whose page shows `pages` one after another (each navigation moves on)."""
    a = FlowAdapter()
    state = {"i": 0, "goto": []}

    async def js(ws, expr, timeout=15.0, await_promise=False):
        return pages[min(state["i"], len(pages) - 1)]

    async def goto(ws, url):
        state["goto"].append(url)
        state["i"] += 1

    async def wait_until(ws, js_expr, timeout, interval=0.1):
        return True

    async def no_challenge(ws):
        return None

    monkeypatch.setattr(a, "_js", js)
    monkeypatch.setattr(a, "goto", goto)
    monkeypatch.setattr(a, "wait_until", wait_until)
    monkeypatch.setattr(a, "detect_challenge", no_challenge)
    return a, state


ERROR_PAGE = {"host": "chromewebdata", "path": "/", "composer": False, "signin": False}
FLOW_PAGE = {"host": "flow.google.com", "path": "/", "composer": False, "signin": False}


def test_flow_error_page_is_reopened_and_then_healthy(monkeypatch):
    a, state = _flow_with_pages(monkeypatch, [ERROR_PAGE, FLOW_PAGE])
    assert asyncio.run(a.check_session(None)) == (True, "ok")
    assert state["goto"] == [FLOW_HOME]


def test_flow_error_page_without_recovery_is_reported_not_reloaded(monkeypatch):
    a, state = _flow_with_pages(monkeypatch, [ERROR_PAGE])
    assert asyncio.run(a.check_session(None, recover=False)) == (False, "page_error")
    assert state["goto"] == []


def test_flow_error_page_that_stays_broken_is_not_healthy(monkeypatch):
    a, state = _flow_with_pages(monkeypatch, [ERROR_PAGE, ERROR_PAGE])
    assert asyncio.run(a.check_session(None)) == (False, "page_error")
    assert state["goto"] == [FLOW_HOME]  # one reload per probe, never a loop


def test_flow_marketing_page_means_account_not_onboarded(monkeypatch):
    a, state = _flow_with_pages(monkeypatch, [dict(FLOW_PAGE, path="/about")])
    assert asyncio.run(a.check_session(None)) == (False, "flow_not_onboarded")
    assert state["goto"] == []


def test_a_hung_probe_times_out_and_the_sweep_goes_on(monkeypatch):
    monkeypatch.setattr(cfg, "SESSION_PROBE_TIMEOUT", 0.2)

    async def hang(ws, timeout=5.0, recover=True):
        await asyncio.sleep(3600)

    async def fine(ws, timeout=5.0, recover=True):
        return True, "ok"

    stuck = _Worker(19901, "stuck", "gemini", "ws://unused", SimpleNamespace(check_session=hang))
    good = _Worker(19902, "good", "gemini", "ws://unused", SimpleNamespace(check_session=fine))
    pool = P.ClusterPool(ports=[])
    pool.workers = [stuck, good]

    problems = asyncio.run(asyncio.wait_for(pool.probe_sessions(), 5))
    assert problems == {"gemini:19901": "probe_failed:timeout"}
    assert stuck.last_probe["reason"] == "probe_failed:timeout" and not stuck.lock.locked()
    assert good.last_probe["ok"] is True


def test_failed_flow_probes_never_show_as_ok_in_the_admin_panel():
    from cluster import instances as inst
    w = WorkerTab(19903, "f", "flow", "ws://unused", FlowAdapter())
    for reason, state in (("page_error", inst.STATE_CRASHED), ("wrong_page", inst.STATE_CRASHED),
                          ("flow_not_onboarded", inst.STATE_LOGIN), ("flow_restricted", inst.STATE_LOGIN),
                          ("login", inst.STATE_LOGIN)):
        w.last_probe = {"ts": 0, "ok": False, "reason": reason}
        assert inst.worker_state(w) == state, reason


def test_after_a_clean_retry_the_next_sweep_probes_every_worker(monkeypatch):
    """The 20 h silence: once no tab needed a retry, every sweep probed an empty list."""
    from cluster import server

    class _Stop(BaseException):
        pass

    w = WorkerTab(19904, "g", "gemini", "ws://unused", SimpleNamespace())
    calls = []

    async def probe_sessions(force=False, workers=None):
        calls.append(None if workers is None else list(workers))
        w.last_probe = {"ts": 0, "ok": True, "reason": "ok"}
        return {}

    real_sleep = asyncio.sleep
    sleeps = []

    async def fake_sleep(sec, *a, **k):
        sleeps.append(sec)
        if len(sleeps) > 3:
            raise _Stop
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    app = SimpleNamespace(state=SimpleNamespace(pool=SimpleNamespace(workers=[w], probe_sessions=probe_sessions)))
    try:
        asyncio.run(server.session_watchdog(app, 600))
    except _Stop:
        pass
    assert len(calls) == 3 and all(c is None for c in calls)  # full sweeps, never workers=[]
