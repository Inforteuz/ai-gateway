"""Why a provider refused a request, and refusals that belong to the provider (2026-12-05).

The 72-hour audit counted 42 Sonnet 5 and 12 GPT 5.6 Terra requests as one code, upstream_rejected.
37 of the Sonnet 5 ones were a picture labelled with the wrong type and 6 a picture the model could
not read; every Terra one was ChatGPT answering that the model had left its live catalog. The log now
keeps a short reason, and a model gone from the provider's catalog is the provider's failure: the
row's stand-in answers instead of the user getting a 400.
"""
import json

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.gateway import upstream_error, upstream_reason
from .conftest import add_key, add_model, add_user, bearer


def _body(message):
    return json.dumps({"error": {"message": message, "type": "invalid_request_error"}}).encode()


@pytest.mark.parametrize(("message", "reason"), [
    ("[400]: messages.0.content.0.image.source.base64: The image was specified using the image/jpeg media type, "
     "but the image appears to be a image/webp image", "image"),
    ("[400]: Could not process image", "image"),
    ("This model's maximum context length is 128000 tokens", "context"),
    ("Model 'gpt-5.6-terra' is not available in the active live catalog for provider 'chatgpt'.", "catalog"),
    ("This authentication style is incompatible with the long context beta header.", "provider"),
    ("tool_use ids were found without tool_result blocks immediately after", "tools"),
    ("Your request was flagged by our content filter", "safety"),
    ("[400]: upstream error", "other"),
])
def test_the_log_keeps_why_the_provider_refused(message, reason):
    assert upstream_reason(_body(message)) == reason


def test_an_unreadable_body_has_no_reason():
    assert upstream_reason(b"<html>bad gateway</html>") == "other"


def test_a_model_gone_from_the_catalog_is_the_providers_failure():
    status, code, *_ = upstream_error(httpx.Response(400), _body(
        "Model 'gpt-5.6-terra' is not available in the active live catalog for provider 'chatgpt'."))
    assert (status, code) == (502, "upstream_error")
    status, code, *_ = upstream_error(httpx.Response(400), _body("[400]: Could not process image"))
    assert (status, code) == (400, "upstream_rejected")       # the client's picture stays the client's


def test_a_chatgpt_account_out_of_its_plan_is_the_providers_failure():
    # 2026-12-09: non-stream Sol requests got upstream_rejected instead of the stand-in's answer.
    message = ("The ChatGPT user has reached their Subscription Sharing usage limit. Ask the user to try "
               "again after their usage limit resets or use an API key instead.")
    status, code, *_ = upstream_error(httpx.Response(400), _body(message))
    assert (status, code) == (502, "upstream_error")
    assert upstream_reason(_body(message)) == "provider"


def test_the_stand_in_answers_a_model_the_provider_dropped(env):
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        if body["model"] == "chatgpt/gpt-old":
            return JSONResponse({"error": {"message": "Model 'gpt-old' is not available in the active live catalog "
                                                      "for provider 'chatgpt'."}}, status_code=400)
        return {"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": "from-reserve"},
                                                     "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"fastpath_enabled": "0", "omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key",
                 "omni_share": "0", "claude_kimi_share": "0", "claude_real_hourly_cap": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "gpt-old", upstream="chatgpt/gpt-old", provider="omni")
    add_model(env, "gpt-old-zaxira", upstream="maxai/gpt-old", provider="omni", listed=0)
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='gpt-old-zaxira' WHERE id='gpt-old'")
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "gpt-old", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "from-reserve"
    failed = env.db.one("SELECT error FROM usage_logs WHERE user_id=? AND status_code<>200 ORDER BY id LIMIT 1", (uid,))
    assert failed is None or failed["error"].endswith(":catalog")


_MAXAI_FULL = ('MaxAI upstream 400: {"code":10117,"detail":"MaxAI is at capacity right now. Upgrade for '
               'uninterrupted access, or try again later.","status":"FAIL"}')


def test_a_provider_at_capacity_is_busy_not_a_refusal():
    # 2026-12-05: MaxAI answered 107 requests in two days with 400 code 10117 "at capacity";
    # GPT 5.6 Terra/Sol users whose request reached it got upstream_rejected instead of the next stand-in.
    assert upstream_reason(_body(_MAXAI_FULL)) == "busy"
    status, code, _, headers, _ = upstream_error(httpx.Response(400), _body(_MAXAI_FULL))
    assert (status, code) == (503, "model_busy")
    assert headers == {"Retry-After": "15"}


def test_the_stand_in_answers_when_the_provider_is_at_capacity(env):
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        if body["model"] == "maxai/gpt-busy":
            return JSONResponse({"error": {"message": _MAXAI_FULL}}, status_code=400)
        return {"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": "from-reserve"},
                                                     "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"fastpath_enabled": "0", "omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key",
                 "omni_share": "0", "claude_kimi_share": "0", "claude_real_hourly_cap": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "gpt-busy", upstream="maxai/gpt-busy", provider="omni")
    add_model(env, "gpt-busy-zaxira", upstream="chatgpt/gpt-busy", provider="omni", listed=0)
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='gpt-busy-zaxira' WHERE id='gpt-busy'")
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "gpt-busy", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "from-reserve"
    failed = env.db.one("SELECT error FROM usage_logs WHERE user_id=? AND status_code<>200 ORDER BY id LIMIT 1", (uid,))
    assert failed is None or failed["error"] == "upstream_400:model_busy:busy"
