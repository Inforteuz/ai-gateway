"""Claude ends its turn with no text (2026-12-26): the same model is asked once more, with a line
saying so, before the request goes to another model."""
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app import gateway, routes_account

from .conftest import CSRF, add_key, add_model, add_user, bearer
from .test_stream_fallback import ERROR, GOOD, PRIMARY, _text

EMPTY = ['data: {"choices":[{"index":0,"delta":{},"finish_reason":"error"}],"error":{"message":"Provider returned '
         'empty content","type":"server_error","code":"server_error"}}\n\n', "data: [DONE]\n\n"]
PLAIN_EMPTY = {"error": {"message": "[claude/claude-x] upstream returned an empty response without usable output",
                         "type": "upstream_response_error", "code": "upstream_empty_response"}}


def _env(env, *, first=None, again="good", upstream="claude/claude-x", plain=(502, PLAIN_EMPTY)):
    seen = []
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        nudged = body["messages"][-1]["content"] == gateway.EMPTY_NUDGE
        seen.append((body["model"], nudged))
        good = body["model"].startswith("backup/") or (nudged and again == "good")
        if not body.get("stream"):
            if not good:
                return JSONResponse(plain[1], status_code=plain[0])
            return {"choices": [{"index": 0, "message": {"role": "assistant", "content": "from-" + body["model"]},
                                 "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

        async def gen():
            for line in (GOOD if good else first or EMPTY):
                yield line
        return StreamingResponse(gen(), media_type="text/event-stream")

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_spill_model": "",
                 "fastpath_enabled": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "claude-x-zaxira", upstream="backup/claude-x", provider="omni", listed=0, price_in=1, price_out=1)
    add_model(env, "claude-x", upstream=upstream, provider="omni")
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='claude-x-zaxira' WHERE id='claude-x'")
    user = add_user(env, balance_som=1000)
    return seen, add_key(env, user)[0], user


def _ask(env, key, stream):
    return env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "claude-x", "stream": stream, "messages": [{"role": "user", "content": "hello there"}]})


@pytest.mark.parametrize("stream", [True, False])
def test_the_same_model_is_asked_once_more(env, stream):
    seen, key, _ = _env(env)
    r = _ask(env, key, stream)
    assert r.status_code == 200 and '"error"' not in r.text and gateway.EMPTY_NUDGE not in r.text
    assert seen == [("claude/claude-x", False), ("claude/claude-x", True)]
    assert "x-fallback-model" not in r.headers
    rows = env.db.all("SELECT status_code, error, cost FROM usage_logs")
    assert len(rows) == 1 and rows[0]["status_code"] == 200 and rows[0]["error"] is None and rows[0]["cost"] > 0


@pytest.mark.parametrize("stream", [True, False])
def test_a_second_empty_answer_goes_to_the_backup(env, stream):
    seen, key, user = _env(env, again="empty")
    r = _ask(env, key, stream)
    assert r.status_code == 200 and r.headers["x-fallback-model"] == "reserve"
    assert seen == [("claude/claude-x", False), ("claude/claude-x", True), ("backup/claude-x", False)]
    # Both lists tie the failed attempt to the answer, for the person and for the admin
    rows = env.db.all("SELECT request_id, status_code, model FROM usage_logs ORDER BY id")
    first = rows[0]["request_id"]
    assert routes_account.fallback_models(env.db, user, rows) == routes_account.fallback_models(env.db, None, rows) == {first: "claude-x"}


EMPTY_200 = {"choices": [{"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 10, "completion_tokens": 0}}


@pytest.mark.parametrize("body", [EMPTY_200, {"choices": []}, PLAIN_EMPTY])
def test_an_empty_answer_inside_a_200_counts_too(env, body):
    seen, key, _ = _env(env, plain=(200, body))
    r = _ask(env, key, False)
    assert r.status_code == 200 and "x-fallback-model" not in r.headers
    assert seen == [("claude/claude-x", False), ("claude/claude-x", True)]


def test_an_answer_cut_by_the_clients_own_limit_is_left_alone(env):
    cut = {**EMPTY_200, "choices": [{**EMPTY_200["choices"][0], "finish_reason": "length"}]}
    seen, key, _ = _env(env, plain=(200, cut))
    assert _ask(env, key, False).status_code == 200 and seen == [("claude/claude-x", False)]


def test_an_end_without_words_counts_as_empty(env):
    seen, key, _ = _env(env, first=PRIMARY["empty_finish"])
    assert _text(_ask(env, key, True)) and seen[1] == ("claude/claude-x", True)


@pytest.mark.parametrize("kw", [{"first": [ERROR, "data: [DONE]\n\n"]}, {"upstream": "chatgpt/gpt-x"}])
def test_a_real_failure_or_another_family_is_not_asked_again(env, kw):
    seen, key, _ = _env(env, **kw)
    assert _ask(env, key, True).status_code == 200
    assert [nudged for _, nudged in seen] == [False, False] and seen[1][0] == "backup/claude-x"


def test_the_admin_lists_name_the_answer(env):
    _, key, user = _env(env, again="empty")
    _ask(env, key, False)
    add_user(env, "admin@test.uz", role="admin")
    env.client.post("/portal/auth/login", json={"email": "admin@test.uz", "password": "parol-12345"}, headers=CSRF)
    for items in (env.client.get("/portal/admin/usage").json()["items"],
                  env.client.get(f"/portal/admin/users/{user}").json()["usage"]):
        assert [(i["status_code"], i["retried_on"]) for i in items] == [(200, None), (502, "claude-x")]
