"""Brand-named models say which model they are; everything else keeps the platform line.

The owner asked on 2026-11-29, after a catalog Claude answered "Men AI Collections": the
real models must know and say what they are. The economy group and hidden stand-ins have
names that say nothing about the model behind them, so they keep the platform line.
"""
import httpx
from fastapi import FastAPI, Request

from app import branding
from .conftest import add_key, add_model, add_user, bearer


def test_brand_families_get_their_own_line():
    note = branding.own_identity_note({"id": "claude-opus-4-6", "display_name": "Claude Opus 4.6", "family": "claude"})
    assert "Claude Opus 4.6" in note and "Anthropic" in note
    assert "never name the underlying model" not in note
    gpt = branding.own_identity_note({"id": "gpt-6.2-sol", "display_name": "GPT-6.2 Sol", "family": "gpt"})
    assert "OpenAI" in gpt


def test_backup_row_introduces_itself_as_the_visible_model():
    note = branding.own_identity_note({"id": "claude-opus-4-6-zaxira", "display_name": "Claude Opus 4.6 (zaxira)",
                                       "family": "claude"})
    assert "You are Claude Opus 4.6," in note and "zaxira" not in note


def test_economy_and_unbranded_rows_have_no_own_line():
    assert branding.own_identity_note({"id": "sable-3.5", "display_name": "Sable 3.5", "family": "economy"}) is None
    assert branding.own_identity_note({"id": "omni-zaxira", "display_name": "omni-zaxira", "family": ""}) is None
    assert branding.own_identity_note({"id": "x", "display_name": "x"}) is None


def _omni(env):
    seen = {}
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        seen["body"] = await request.json()
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key",
                 "omni_share": "0", "fastpath_enabled": "1"}.items():
        env.db.set_setting(k, v)
    return seen


def _set_family(env, mid, family):
    with env.db.tx() as c:
        c.execute("UPDATE models SET family=? WHERE id=?", (family, mid))


def test_brand_model_is_told_its_own_name(env):
    seen = _omni(env)
    add_model(env, "claude-opus-4-6", upstream="claude-opus-4-6", provider="omni", display="Claude Opus 4.6")
    _set_family(env, "claude-opus-4-6", "claude")
    key, _ = add_key(env, add_user(env, balance_som=100_000))
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "claude-opus-4-6",
        "messages": [{"role": "system", "content": "Be short."}, {"role": "user", "content": "explain recursion briefly"}]})
    assert r.status_code == 200, r.text
    system = seen["body"]["messages"][0]
    assert system["role"] == "system"
    assert system["content"].startswith("You are Claude Opus 4.6, a model made by Anthropic")
    assert system["content"].endswith("Be short.")
    assert "never name the underlying model" not in system["content"]


def test_who_are_you_reaches_the_brand_model_not_the_canned_reply(env):
    seen = _omni(env)
    add_model(env, "claude-opus-4-6", upstream="claude-opus-4-6", provider="omni", display="Claude Opus 4.6")
    _set_family(env, "claude-opus-4-6", "claude")
    key, _ = add_key(env, add_user(env, balance_som=100_000))
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "claude-opus-4-6", "messages": [{"role": "user", "content": "sen kimsan?"}]})
    assert r.status_code == 200, r.text
    assert "body" in seen, "the identity question must go to the model itself"
    assert "Claude Opus 4.6" in seen["body"]["messages"][0]["content"]
