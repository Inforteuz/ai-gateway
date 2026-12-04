"""A queued request does not wait for the next request's clean chat (2026-12-05).

The 72-hour audit measured Gemini dispatch waits of 75 s at p95 while prewarm ran after 5 of 8
answers: a request queued behind the preparation for "the next request" waited for the page reset.
A waiting request now cancels that preparation, and none starts while a request is queued.
"""
import asyncio
import time

from cluster import balancer as B
from .test_audit_regressions import _Worker, _bal, queue_cfg  # noqa: F401  (fixture)


class _Preparing(_Worker):
    """A tab whose prewarm holds its lock for 30 s, the way a page reset does on a slow account."""

    def __init__(self):
        super().__init__(model="gemini", delay=0.01)
        self.prewarm_task = None
        self.prewarm_cancelled = False

    async def prewarm(self):
        async with self.lock:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.prewarm_cancelled = True
                raise


def test_a_waiting_request_stops_the_prewarm_and_takes_the_tab(queue_cfg, monkeypatch):
    monkeypatch.setattr(B.cfg, "PREWARM_ENABLED", True)
    tab = _Preparing()
    bal = _bal(tab)

    async def run():
        tab.prewarm_task = asyncio.create_task(tab.prewarm())
        await asyncio.sleep(0.01)                       # the preparation holds the tab
        t0 = time.monotonic()
        answer = await bal.execute("hi", "gemini", timeout_per_worker=5)
        return answer, time.monotonic() - t0

    (text, _model, worker, _images), took = asyncio.run(run())
    assert worker is tab and text == "ok:hi"
    assert tab.prewarm_cancelled and took < 2          # not the 30 s preparation


def test_no_prewarm_starts_while_a_request_waits_for_the_model(queue_cfg, monkeypatch):
    monkeypatch.setattr(B.cfg, "PREWARM_ENABLED", True)
    tab = _Preparing()
    bal = _bal(tab)
    bal._waiting["gemini"] = 1                          # another request is queued for this model
    asyncio.run(bal.execute("hi", "gemini", timeout_per_worker=5))
    assert tab.prewarm_task is None
