"""A stand-in that keeps failing sits out a while (2026-12-05).

The 72-hour audit: Kimi Web failed 33 of 101 requests. Two of its three connections had an expired
session (401) for a day, and each failure cost the user a wasted attempt before Claude answered. A
route with 4 failures in its last 10 attempts is now left alone for 5 minutes; one failure still
means 30 s, and the Claude turn goes to the next stand-in meanwhile.
"""
import asyncio
import time
from types import SimpleNamespace

from app import capacity
from app.common import ApiError


def _state():
    return SimpleNamespace(route_backoff={}, route_outcomes={})


ROW = {"id": "claude-kimiweb-zaxira", "provider": "omni"}
FAIL = ApiError(502, "upstream_error", "x")


def test_one_failure_is_a_short_pause():
    st = _state()
    capacity.route_failed(st, ROW, FAIL)
    assert 25 < st.route_backoff[ROW["id"]] - time.monotonic() <= 30


def test_a_route_failing_four_of_ten_sits_out_five_minutes():
    st = _state()
    for ok in (True, False, True, False, True, False):
        capacity.route_ok(st, ROW) if ok else capacity.route_failed(st, ROW, FAIL)
    assert st.route_backoff[ROW["id"]] - time.monotonic() <= 30          # 3 of 6: still short
    capacity.route_failed(st, ROW, FAIL)
    assert st.route_backoff[ROW["id"]] - time.monotonic() > 250          # 4 of 7: out for 5 min
    assert not capacity.route_ready(st, ROW)
    assert list(st.route_outcomes[ROW["id"]]) == []                       # a fresh window afterwards


def test_successes_keep_a_route_in(monkeypatch):
    st = _state()
    for _ in range(3):
        capacity.route_failed(st, ROW, FAIL)
        for _ in range(4):
            capacity.route_ok(st, ROW)
    assert st.route_backoff[ROW["id"]] - time.monotonic() <= 30          # 3 of the last 10


def test_a_resting_kimi_web_turn_goes_to_kimi_code(monkeypatch):
    rows = {"claude-kimiweb-zaxira": {"id": "claude-kimiweb-zaxira", "provider": "omni"},
            "claude-kimi-zaxira": {"id": "claude-kimi-zaxira", "provider": "omni"}}

    class DB:
        def one(self, sql, args=()):
            if "kiro/%" in args:
                return None
            return rows.get(args[0])

    settings = {"claude_kimi_model": "claude-kimi-zaxira", "claude_kimi_web_model": "claude-kimiweb-zaxira",
                "claude_kimi_share": "100", "claude_kimi_web_share": "100", "claude_real_hourly_cap": "0",
                "omni_base_url": "http://omni/v1", "omni_api_key": "k"}
    model = {"id": "claude-opus-x", "family": "claude", "provider": "omni", "upstream_name": "claude-opus-x"}
    st = _state()
    healthy = lambda row: capacity.route_ready(st, row)  # noqa: E731
    row, reason = asyncio.run(capacity.claude_kimi_target(DB(), settings, model, healthy=healthy))
    assert row["id"] == "claude-kimiweb-zaxira" and reason == "kimi_web_share"
    st.route_backoff["claude-kimiweb-zaxira"] = time.monotonic() + 300
    row, reason = asyncio.run(capacity.claude_kimi_target(DB(), settings, model, healthy=healthy))
    assert row["id"] == "claude-kimi-zaxira" and reason == "kimi_share"
    st.route_backoff["claude-kimi-zaxira"] = time.monotonic() + 300
    assert asyncio.run(capacity.claude_kimi_target(DB(), settings, model, healthy=healthy)) is None  # Claude answers
