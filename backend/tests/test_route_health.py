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


def test_a_request_the_provider_refused_for_what_it_sent_does_not_rest_the_route():
    # 2026-12-09: one Codex chat with an empty tool call_id failed 3 times on ChatGPT and
    # gpt-6.1-sol rested 300 s for every user.
    st = _state()
    refused = ApiError(502, "upstream_error", "x")
    refused.request_side = True
    for _ in range(capacity.ROUTE_SICK_FAILS + 2):
        capacity.route_failed(st, ROW, refused)
    assert capacity.route_ready(st, ROW)
    assert list(st.route_outcomes.get(ROW["id"], [])) == []
    assert ApiError(502, "upstream_error", "x").request_side is False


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


# --- First output of a whole answer (2026-12-05: 113 of 1 439 requests had the figure) -------------

def _omni_env(env, answer_status=200):
    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from .conftest import add_key, add_model, add_user

    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        if answer_status != 200:
            return JSONResponse({"error": {"message": "Could not process image"}}, status_code=answer_status)
        return {"model": "m", "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello"},
                                           "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"fastpath_enabled": "0", "omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key",
                 "omni_share": "0", "claude_kimi_share": "0", "claude_real_hourly_cap": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "gpt-x", upstream="chatgpt/gpt-x", provider="omni")
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    return uid, key


def _attribution(env, uid):
    from app import attribution
    row = env.db.one("SELECT status_code, ttfb_ms, attribution FROM usage_logs WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,))
    return row, attribution.unpack(row["attribution"])


def test_a_whole_answer_records_its_first_output(env):
    from .conftest import bearer
    uid, key = _omni_env(env)
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "gpt-x", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    row, attr = _attribution(env, uid)
    assert attr["first_output_ms"] == row["ttfb_ms"]


def test_a_refused_request_has_no_first_output(env):
    from .conftest import bearer
    uid, key = _omni_env(env, answer_status=400)
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "gpt-x", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 400
    row, attr = _attribution(env, uid)
    assert "first_output_ms" not in attr


# --- A resting primary is skipped; a dead one rests longer (2026-12-05) ------------------------------
# ChatGPT dropped gpt-5.6-sol/terra from its catalog: every request lost a failed hop before
# gpt-maxai-zaxira answered.

def _sick(st):
    for _ in range(capacity.ROUTE_SICK_FAILS):
        capacity.route_failed(st, ROW, FAIL)


def _rest_over(st):
    st.route_backoff[ROW["id"]] = time.monotonic() - 1


def test_a_route_failing_again_after_its_rest_rests_twice_as_long_up_to_an_hour():
    st = _state()
    _sick(st)
    rests = []
    for _ in range(6):
        _rest_over(st)
        capacity.route_failed(st, ROW, FAIL)
        rests.append(round(st.route_backoff[ROW["id"]] - time.monotonic()))
    assert rests == [600, 1200, 2400, 3600, 3600, 3600]


def test_failures_during_a_rest_do_not_lengthen_it():
    st = _state()
    _sick(st)
    capacity.route_failed(st, ROW, FAIL)                                   # a request already under way
    assert st.route_backoff[ROW["id"]] - time.monotonic() <= 300


def test_a_success_ends_the_long_rests():
    st = _state()
    _sick(st)
    _rest_over(st)
    capacity.route_ok(st, ROW)
    capacity.route_failed(st, ROW, FAIL)
    assert st.route_backoff[ROW["id"]] - time.monotonic() <= 30


def _primary_env(env, *, vision=False):
    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from .conftest import add_key, add_model, add_user

    calls = []
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        calls.append(body["model"])
        if body["model"] == "chatgpt/gpt-x":
            return JSONResponse({"error": {"message": "not in the live catalog"}}, status_code=502)
        return {"model": "m", "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello"},
                                           "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"fastpath_enabled": "0", "omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key",
                 "omni_share": "0", "claude_kimi_share": "0", "claude_real_hourly_cap": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "gpt-x", upstream="chatgpt/gpt-x", provider="omni")
    add_model(env, "gpt-x-zaxira", upstream="maxai/gpt-x", provider="omni", listed=0)
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='gpt-x-zaxira' WHERE id='gpt-x'")
    key, _ = add_key(env, add_user(env, balance_som=1000))
    return calls, key


def test_a_resting_primary_goes_straight_to_its_stand_in_and_comes_back_after_the_rest(env):
    from .conftest import bearer
    calls, key = _primary_env(env)
    body = {"model": "gpt-x", "messages": [{"role": "user", "content": "hi"}]}

    r = env.client.post("/v1/chat/completions", headers=bearer(key), json=body)
    assert r.status_code == 200 and r.json()["model"] == "gpt-x"
    assert calls == ["chatgpt/gpt-x", "maxai/gpt-x"]                       # the failed hop, once

    calls.clear()
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json=body)
    assert r.status_code == 200 and r.json()["model"] == "gpt-x"
    assert calls == ["maxai/gpt-x"]                                        # no failed hop while it rests

    env.app.state.route_backoff["gpt-x"] = time.monotonic() - 1           # the rest is over
    calls.clear()
    env.client.post("/v1/chat/completions", headers=bearer(key), json=body)
    assert calls[0] == "chatgpt/gpt-x"                                     # one try of the primary


def test_a_pinned_model_is_not_moved_off_its_resting_route(env):
    from .conftest import bearer
    calls, key = _primary_env(env)
    env.app.state.route_backoff["gpt-x"] = time.monotonic() + 300
    env.app.state.route_backoff["gpt-x-zaxira"] = time.monotonic() + 300  # the stand-in rests too
    calls.clear()
    env.client.post("/v1/chat/completions", headers=bearer(key),
                    json={"model": "gpt-x", "messages": [{"role": "user", "content": "hi"}]})
    assert calls[0] == "chatgpt/gpt-x"                                     # nothing better: tried as before
