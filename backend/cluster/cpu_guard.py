"""Reloads a browser tab whose page keeps burning CPU while nobody uses it.

MEASURED 2026-12-24: a provider's page drew a decoration on every frame, and in software rendering
that kept a whole core busy for the 30 hours since the last restart. Nothing noticed: the browser
answered, the session was fine and the memory stayed low. Such pages cost every other browser on
the machine its speed.

The cure is the mildest one that works: the idle tabs of that browser are quieted again
(`quiet_page`, the adapter's own session check) and then reloaded. The browser itself is NEVER
restarted here, so sign-ins are not at risk, and a tab that is answering is never touched.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import logs
from . import memory_guard as mg

log = logs.get("cpu_guard")

INTERVAL = int(os.getenv("SF_CLUSTER_CPU_GUARD_INTERVAL", "60"))      # seconds; 0 = off
# One browser's share of ONE core, all its processes together. An idle provider page takes 2-20 %.
THRESHOLD = float(os.getenv("SF_CLUSTER_CPU_GUARD_PERCENT", "60"))
# This many samples in a row above it, without a request in between, before anything is done
SAMPLES = int(os.getenv("SF_CLUSTER_CPU_GUARD_SAMPLES", "10"))
MAX_PER_DAY = int(os.getenv("SF_CLUSTER_CPU_GUARD_MAX_PER_DAY", "3"))
_TICKS = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


@dataclass
class State:
    ticks: Dict[int, int] = field(default_factory=dict)   # pid -> CPU ticks at the last sample
    at: float = 0.0
    percent: float = 0.0
    hot: int = 0
    reloads: List[float] = field(default_factory=list)
    gave_up: bool = False


_states: Dict[int, State] = {}


def read_ticks(proc: Optional[Path] = None) -> Dict[int, Dict[int, int]]:
    """{instance: {pid: user + system ticks}} of every browser process."""
    out: Dict[int, Dict[int, int]] = {}
    try:
        entries = list((proc or mg.PROC).iterdir())
    except OSError:
        return out
    for d in entries:
        if not d.name.isdigit():
            continue
        try:
            cmd = mg._read_cmdline(d)
            if "chrome" not in cmd.split(" ", 1)[0]:
                continue
            m = mg._PROFILE_RE.search(cmd)
            if not m:
                continue
            fields = d.joinpath("stat").read_text().rsplit(")", 1)[1].split()
            out.setdefault(int(m.group(1)), {})[int(d.name)] = int(fields[11]) + int(fields[12])
        except (OSError, IndexError, ValueError):
            continue      # the process exited in the meantime
    return out


def sample(st: State, ticks: Dict[int, int], now: float) -> Optional[float]:
    """CPU share since the last sample, in percent of one core; None on the first one."""
    before, at = st.ticks, st.at
    st.ticks, st.at = ticks, now
    if not before or now <= at:
        return None
    # A process that started in between is counted from zero, one that ended is left out
    used = sum(max(0, t - before.get(pid, 0)) for pid, t in ticks.items())
    st.percent = round(100.0 * used / _TICKS / (now - at), 1)
    return st.percent


async def _reload_tabs(workers: list) -> int:
    """Quiets and reloads the browser's idle tabs. Returns how many were reloaded."""
    done = 0
    for w in workers:
        if w.lock.locked():
            continue
        async with w.lock:
            try:
                async with await w.connect(open_timeout=8) as ws:
                    await mg.cdp.call(ws, "Page.reload", timeout=15)
                    await asyncio.sleep(2.0)
                    await w.adapter.wait_for_input(ws, timeout=15)
                    # Reports the session and puts the page's own quieting back
                    ok, reason = await w.adapter.check_session(ws, timeout=8, recover=False)
                w.apply_probe(ok, reason)
                w.warm_since = 0.0
                done += 1
            except Exception as e:
                log.warning("cpu: #%d %s reload failed: %s", w.browser_port - mg.BASE_PORT, w.model_name, type(e).__name__)
    return done


async def run_once(pool, busy: set, now: Optional[float] = None) -> List[Dict[str, Any]]:
    now = time.time() if now is None else now
    all_ticks = await asyncio.get_running_loop().run_in_executor(None, read_ticks)
    events: List[Dict[str, Any]] = []
    for port in pool.ports:
        st = _states.setdefault(port, State())
        percent = sample(st, all_ticks.get(port - mg.BASE_PORT, {}), now)
        workers = [w for w in pool.workers if w.browser_port == port]
        used = port in busy or any(w.lock.locked() or now - w.last_used < INTERVAL * 2 for w in workers)
        if percent is None or percent < THRESHOLD or used or not workers:
            if percent is not None and percent < THRESHOLD:
                st.gave_up = False
            st.hot = 0
            continue
        st.hot += 1
        if st.hot < SAMPLES:
            continue
        st.hot = 0
        model = workers[0].model_name
        st.reloads = [t for t in st.reloads if now - t < mg.DAY]
        if len(st.reloads) >= MAX_PER_DAY:
            if not st.gave_up:
                st.gave_up = True
                events.append(mg._event(port, model, "cpu_high", auto=True, ok=False,
                                        summary=f"protsessor {percent:.0f}%, sahifani yangilash yordam bermadi"))
            continue
        st.reloads.append(now)
        busy.add(port)
        try:
            n = await _reload_tabs(workers)
        finally:
            busy.discard(port)
        events.append(mg._event(port, model, "cpu_reload", auto=True, ok=n > 0,
                                summary=f"bo'sh turgan sahifa protsessorni {percent:.0f}% band qildi, "
                                        + (f"{n} ta tab yangilandi" if n else "tab yangilanmadi")))
        break       # one browser per cycle
    return events


def report() -> List[Dict[str, Any]]:
    return [{"instance": port - mg.BASE_PORT, "port": port, "cpu_percent": st.percent, "hot_samples": st.hot,
             "reloads_24h": sum(1 for t in st.reloads if time.time() - t < mg.DAY)}
            for port, st in sorted(_states.items())]
