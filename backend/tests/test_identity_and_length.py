"""2026-12-02 regressions seen from a desktop agent client.

* Switching to a Claude model, the client checks it with max_tokens=1; the model stops at the
  limit before any text and the gateway answered 502 "did not return an answer".
* Fable behind a ~125k-character system prompt answered "I am Sable": the prompt's middle was
  cut to fit the web chat's input field. The name now also sits next to the task.
"""
import httpx
from fastapi import FastAPI

from cluster import compose
from .conftest import add_key, add_model, add_user, bearer


def test_a_reply_cut_by_the_clients_own_token_limit_is_not_a_failure(env):
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat():
        return {"model": "claude-sonnet-5", "choices": [
            {"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 175, "completion_tokens": 1}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"fastpath_enabled": "0", "omni_base_url": "http://front-tunnel:20128/v1",
                 "omni_api_key": "omni-key", "omni_share": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "claude-sonnet-5", upstream="claude-sonnet-5", provider="omni")
    key, _ = add_key(env, add_user(env, balance_som=1000))
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "claude-sonnet-5", "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]})
    assert r.status_code == 200 and r.json()["choices"][0]["finish_reason"] == "length"


def test_the_platform_name_survives_a_huge_system_prompt():
    huge = "You are a helpful desktop assistant. " * 4000          # ~148k characters
    prompt = compose.compile_prompt(
        [{"role": "system", "content": huge}, {"role": "user", "content": "Salom Fable"}],
        catalog_name="Fable 5.1")
    fitted = compose.fit_prompt(prompt, 100_000)
    assert len(fitted) <= 100_000
    tail = fitted[fitted.index("[Identity]:"):]
    assert "You are Fable 5.1" in tail and tail.rstrip().endswith("Salom Fable")


def test_no_identity_block_without_a_catalog_name():
    assert "[Identity]:" not in compose.compile_prompt([{"role": "user", "content": "hi"}])
