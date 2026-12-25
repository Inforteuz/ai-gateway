"""An outage of the server's own internet connection ends a picture early (app/netcheck.py, 2026-12-25)."""
import asyncio
import time

import pytest

from app import netcheck
from .test_image_pro_backup import _draw, _env


def _fast(monkeypatch, answers):
    """Rounds every 50 ms; `answers` gives how many of the targets answer in each round (the last one repeats)."""
    for name, value in (("FIRST_LOOK", 0.0), ("EVERY", 0.05), ("WINDOW", 0.2)):
        monkeypatch.setattr(netcheck, name, value)
    seen = {"calls": 0}
    n = len(netcheck.TARGETS)

    async def reach(host, port):
        i, target = divmod(seen["calls"], n)
        seen["calls"] += 1
        return target < answers[min(i, len(answers) - 1)]

    monkeypatch.setattr(netcheck, "_reach", reach)
    return seen


def test_a_picture_ends_early_when_the_way_out_is_down(env, monkeypatch):
    _fast(monkeypatch, [0])
    calls, key = _env(env, cluster_status=200, cluster_delay=5)
    t = time.monotonic()
    r = _draw(env, key)
    assert time.monotonic() - t < 4
    assert r.status_code == 503 and r.json()["error"]["code"] == "network_down"
    assert "internet connection" in r.json()["error"]["message"] and r.headers["retry-after"] == "60"
    assert calls["omni"] == 0                       # the backup is behind the same way out
    row = env.db.one("SELECT error, cost FROM usage_logs WHERE status_code=503")
    assert row["error"] == "network_down" and row["cost"] == 0


def test_an_outage_does_not_switch_the_model_off(env, monkeypatch):
    _fast(monkeypatch, [0])
    _, key = _env(env, cluster_status=200, cluster_delay=5)
    codes = [_draw(env, key).json()["error"]["code"] for _ in range(4)]
    assert codes == ["network_down"] * 4            # never model_temporarily_unavailable
    assert not getattr(env.app.state, "route_backoff", {})


@pytest.mark.parametrize("answers", [[3], [0, 0, 3, 0, 0, 3], [1]])
def test_a_working_or_shaky_connection_lets_the_picture_finish(env, monkeypatch, answers):
    _fast(monkeypatch, answers * 30 if len(answers) > 1 else answers)
    calls, key = _env(env, cluster_status=200, cluster_delay=1)
    assert _draw(env, key).status_code == 200 and calls["omni"] == 0


def test_a_short_gap_is_not_an_outage(monkeypatch):
    monkeypatch.setattr(netcheck, "WINDOW", 12.0)
    w = netcheck.Watch()
    w.rounds.extend([(0.0, 3), (3.0, 0), (6.0, 0), (9.0, 0)])
    assert not w.down()
    w.rounds.extend([(12.0, 0), (15.0, 0), (18.0, 0)])
    assert w.down()
    w.rounds.append((21.0, 2))
    assert not w.down()


def test_pictures_in_progress_share_the_rounds(monkeypatch):
    seen = _fast(monkeypatch, [3])

    async def run():
        w = netcheck.Watch()
        await asyncio.gather(*(w.look() for _ in range(10)))
    asyncio.run(run())
    assert seen["calls"] == len(netcheck.TARGETS)


def test_a_fault_in_the_check_does_not_read_as_an_outage(monkeypatch):
    async def broken(self):
        raise RuntimeError("check broke")
    monkeypatch.setattr(netcheck.Watch, "until_down", broken)

    class State:
        net_watch = None

    async def slow():
        await asyncio.sleep(0.05)
        return "picture"
    assert asyncio.run(netcheck.guarded(State(), slow())) == "picture"
