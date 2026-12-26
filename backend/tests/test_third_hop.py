"""The third backup (owner's call 2026-12-26): a request walks the model, its stand-in, that row's
fallback and one more. Until then the third row of a `fallback_to` chain was never reached.
"""
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import gateway, routes_account, routes_playground

from .conftest import add_key, add_model, add_user, bearer

CHAIN = ["sable-x", "one-zaxira", "two-zaxira", "three-zaxira", "four-zaxira"]


@pytest.fixture
def chain(env):
    calls, answers = [], {}
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        name = (await request.json())["model"]
        calls.append(name)
        status = answers.get(name, 429)
        if status == 200:
            return {"model": name, "choices": [{"index": 0, "message": {"role": "assistant", "content": "from " + name},
                                                "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        return JSONResponse({"error": {"message": "Request too large for model" if status == 413 else "cooling down"}},
                            status_code=status)

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_spill_model": "",
                 "fastpath_enabled": "0"}.items():
        env.db.set_setting(k, v)
    for i, name in enumerate(CHAIN):
        add_model(env, name, upstream="up-" + str(i), provider="omni", **({} if i == 0 else {"listed": 0, "price_in": 1, "price_out": 1}))
    with env.db.tx() as c:
        for name, nxt in zip(CHAIN, CHAIN[1:]):
            c.execute("UPDATE models SET fallback_to=? WHERE id=?", (nxt, name))
    user = add_user(env, balance_som=1000)
    key, _ = add_key(env, user)
    return calls, answers, key, user


def _ask(env, key, text="hello there"):
    return env.client.post("/v1/chat/completions", headers=bearer(key),
                           json={"model": "sable-x", "messages": [{"role": "user", "content": text}]})


def test_the_third_backup_answers_when_the_first_two_fail(env, chain):
    calls, answers, key, user = chain
    answers["up-3"] = 200
    r = _ask(env, key)
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "from up-3", r.text
    assert calls == ["up-0", "up-1", "up-2", "up-3"]
    assert r.json()["model"] == "sable-x" and r.headers["x-fallback-model"] == "reserve"
    rows = env.db.all("SELECT request_id, status_code, cost, model FROM usage_logs ORDER BY id")
    base = rows[0]["request_id"]
    assert [x["request_id"] for x in rows] == [base, base + "f", base + "ff", base + "fff"]
    assert [x["cost"] for x in rows] == [0, 0, 0, 10 * 10_000 + 5 * 30_000]      # charged once, at the asked model's price
    # The account page ties every failed attempt to the answer
    assert routes_account.fallback_models(env.db, user, rows) == {base + "f" * i: "sable-x" for i in range(3)}
    assert routes_playground.REQUEST_ID.match(base + "fff") and not routes_playground.REQUEST_ID.match(base + "ffff")


def test_nothing_is_tried_past_the_third(env, chain):
    calls, answers, key, _user = chain
    answers["up-4"] = 200
    assert _ask(env, key).status_code == 503
    assert calls == ["up-0", "up-1", "up-2", "up-3"]


def test_a_request_too_long_for_the_third_is_not_sent_to_it(env, chain):
    calls, answers, key, _user = chain
    answers["up-3"] = 200
    env.db.conn().execute("UPDATE models SET context_window=500 WHERE id='three-zaxira'")
    assert _ask(env, key, "word " * 2000).status_code == 503
    assert calls == ["up-0", "up-1", "up-2"]
    assert _ask(env, key).status_code == 200


def test_a_refusal_by_the_third_leaves_the_retryable_error(env, chain):
    # Groq answers 413 past its tokens-per-minute limit: the client must not read that its request is wrong
    calls, answers, key, _user = chain
    answers["up-3"] = 413
    r = _ask(env, key)
    assert calls[-1] == "up-3" and r.status_code == 503, r.text
    assert "too large" not in r.text


def test_the_third_is_not_started_late(env, chain, monkeypatch):
    calls, answers, key, _user = chain
    answers["up-3"] = 200
    monkeypatch.setattr(gateway, "THIRD_HOP_WITHIN", 0.0)
    assert _ask(env, key).status_code == 503 and calls == ["up-0", "up-1", "up-2"]


def test_a_chain_that_loops_stops(env, chain):
    calls, _answers, key, _user = chain
    env.db.conn().execute("UPDATE models SET fallback_to='one-zaxira' WHERE id='two-zaxira'")
    assert _ask(env, key).status_code == 503
    assert calls == ["up-0", "up-1", "up-2"]


def test_streaming_reaches_the_third_too(env, chain):
    calls, answers, key, _user = chain
    answers["up-3"] = 413
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "sable-x", "stream": True, "messages": [{"role": "user", "content": "hello there"}]})
    assert calls == ["up-0", "up-1", "up-2", "up-3"] and r.status_code == 503, r.text


# --- backups that cannot call tools (kimi-web, 2026-12-26) ---------------------------------------

TOOLS = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {}}}}]


def _web(env, *names):
    with env.db.tx() as c:
        for n in names:
            c.execute("UPDATE models SET upstream_name=? WHERE id=?", ("kimi-web/" + n, n))


@pytest.mark.parametrize("web, tools, want", [
    (["two-zaxira"], True, ["up-0", "up-1", "up-3"]),                    # second backup skipped
    (["one-zaxira"], True, ["up-0", "up-2", "up-3"]),                    # first backup skipped
    (["one-zaxira", "two-zaxira"], True, ["up-0", "up-3"]),
    (["two-zaxira"], False, ["up-0", "up-1", "kimi-web/two-zaxira", "up-3"]),
])
def test_a_request_with_tools_skips_backups_that_cannot_call_them(env, chain, web, tools, want):
    calls, answers, key, _user = chain
    _web(env, *web)
    answers["up-3"] = 200
    body = {"model": "sable-x", "messages": [{"role": "user", "content": "hello there"}]}
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={**body, "tools": TOOLS} if tools else body)
    assert r.status_code == 200, r.text
    assert calls == want


def test_a_chain_with_no_tool_source_ends_without_it(env, chain):
    from app import capacity
    _web(env, "three-zaxira", "four-zaxira")
    assert capacity.tool_stand_in(env.db, "three-zaxira", True) is None
    assert capacity.tool_stand_in(env.db, "three-zaxira", False) == "three-zaxira"
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='three-zaxira' WHERE id='four-zaxira'")      # a loop ends too
    assert capacity.tool_stand_in(env.db, "three-zaxira", True) is None
