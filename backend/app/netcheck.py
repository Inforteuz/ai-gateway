"""Is this server's way out to the internet up? Asked only while a picture is being drawn.

2026-12-24 20:14-20:19: the office network refused the server's outgoing connections. Every picture
waited out its whole limit (164 s) in a browser that could not reach its site, then the backup
failed for the same reason, and the three failures switched Image Pro off for half an hour though
nothing was wrong with it. Now the request ends within seconds with a code of its own.

One lost connection is no outage: on the same evening pictures finished through a gap of a few
seconds. So the way out counts as down only when nearly every attempt has failed for WINDOW seconds
and the latest round had no success at all.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque

# Addresses, not names: a name lookup would add load on the office resolver and fail for its own reasons.
TARGETS = (("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443))
FIRST_LOOK = 2.0         # most requests that fail at once, and every test, never open a connection
EVERY = 3.0
WINDOW = 12.0
FAIL_SHARE = 0.9         # one round that got through within the window is enough to keep waiting
CONNECT_TIMEOUT = 2.5
KEEP = 60.0


class NetworkDown(Exception):
    """The server cannot reach the internet; the request was given up."""


async def _reach(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), CONNECT_TIMEOUT)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


class Watch:
    """The latest rounds, shared by every picture in progress: ten pictures still make one round."""

    def __init__(self):
        self.rounds: deque[tuple[float, int]] = deque()      # (when, how many targets answered)
        self.lock = asyncio.Lock()

    async def look(self) -> None:
        async with self.lock:
            if self.rounds and time.monotonic() - self.rounds[-1][0] < EVERY * 0.9:
                return
            answered = sum(await asyncio.gather(*(_reach(h, p) for h, p in TARGETS)))
            t = time.monotonic()
            self.rounds.append((t, answered))
            while self.rounds[0][0] < t - KEEP:
                self.rounds.popleft()

    def down(self) -> bool:
        if not self.rounds or self.rounds[-1][1]:
            return False
        end = self.rounds[-1][0]
        recent = [r for r in self.rounds if r[0] >= end - WINDOW - EVERY]
        if end - recent[0][0] < WINDOW:
            return False
        failed = 1 - sum(n for _, n in recent) / (len(recent) * len(TARGETS))
        return failed >= FAIL_SHARE

    async def until_down(self) -> None:
        await asyncio.sleep(FIRST_LOOK)
        while True:
            await self.look()
            if self.down():
                return
            await asyncio.sleep(EVERY)


async def guarded(state, sending):
    """Awaits `sending`; raises NetworkDown (and cancels it) once the way out is down."""
    if getattr(state, "net_watch", None) is None:
        state.net_watch = Watch()
    task = asyncio.ensure_future(sending)
    watch = asyncio.ensure_future(state.net_watch.until_down())
    try:
        await asyncio.wait({task, watch}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done() and watch.exception() is None:
            raise NetworkDown
        return await task       # also when the check itself broke: that is no outage
    finally:
        for t in (task, watch):
            t.cancel()
        await asyncio.gather(task, watch, return_exceptions=True)
