"""New Claude, GPT and Gemini models join the catalog by themselves (2026-12-20)."""
import asyncio
import json

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app import model_discovery as md
from app.benchmark import Task

from .conftest import add_model

TASKS = [Task("Matematika", "What is 2+2? Number only.", lambda a: "4" in a),
         Task("Kod", "Say hi", lambda a: "hi" in a.lower())]


def _env(env, monkeypatch, *, omni_models, pool_models=(), answers=None, dead=()):
    """One fake world; change calls["omni"], calls["pool"], calls["dead"] between rounds."""
    calls = {"chat": [], "telegram": [], "omni": list(omni_models), "pool": list(pool_models), "dead": set(dead)}
    answers = answers or {}
    ext = FastAPI()

    @ext.get("/v1/models")
    async def models(request: Request):
        ids = calls["pool"] if request.url.hostname == "pool" else calls["omni"]
        return {"data": [{"id": i} for i in ids]}

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        calls["chat"].append(body["model"])
        if body["model"] in calls["dead"]:
            return JSONResponse({"error": {"message": "no"}}, status_code=503)
        prompt = body["messages"][-1]["content"]
        text = answers.get(prompt, "4 hi ok")
        if body.get("stream"):
            async def gen():
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": "The sky "}}]}) + "\n\n"
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": "is blue."}}]}) + "\n\n"
                yield "data: " + json.dumps({"choices": [], "usage": {"completion_tokens": 40}}) + "\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(gen(), media_type="text/event-stream")
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_spill_model": "",
                 "pool_base_url": "http://pool:8088/v1", "pool_api_key": "pool-key"}.items():
        env.db.set_setting(k, v)

    async def tg(app, text):
        calls["telegram"].append(text)
        return True, "ok"
    monkeypatch.setattr(md.monitor, "send_telegram", tg)
    monkeypatch.setattr(md, "TASKS", TASKS)
    monkeypatch.setattr(md, "BENCH_PAUSE", 0)
    add_model(env, "claude-opus-5-5", upstream="claude/claude-opus-5-5", provider="omni", price_in=4, price_out=20)
    add_model(env, "gpt-6.2-sol", upstream="chatgpt/gpt-6.2-sol", provider="omni", price_in=2, price_out=10)
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='claude', display_name='Claude Opus 5.5' WHERE id='claude-opus-5-5'")
        c.execute("UPDATE models SET family='gpt', display_name='GPT-6.2 Sol' WHERE id='gpt-6.2-sol'")
    return calls


def _run(env):
    return asyncio.run(md.check_once(env.app, force=True))


def _state(env):
    return json.loads(env.db.get_settings()[md.STATE_KEY])


def test_names_and_tiers():
    assert md.base_id("chatgpt/gpt-6.4-sol-high", "chatgpt/") == "gpt-6.4-sol"
    assert md.base_id("claude/claude-opus-6-20270101", "claude/") == "claude-opus-6"
    assert md.tier("gpt", "gpt-6.3-astra-ultra") == "astra-ultra" and md.tier("claude", "claude-opus-6-1") == "opus"
    assert md.display_name("claude", "claude-opus-6-1") == "Claude Opus 6.1"
    assert md.display_name("gpt", "gpt-6.4-astra-ultra") == "GPT-6.4 Astra Ultra"
    assert md.display_name("gemini", "gemini-4-flash-lite") == "Gemini 4 Flash Lite"
    assert md.candidates("gpt", ["chatgpt/gpt-6.4-sol", "chatgpt/gpt-6.4-sol-low", "chatgpt/gpt-image-2",
                                 "openai/gpt-7-sol"]) == {"gpt-6.4-sol"}


def test_the_first_round_only_records_what_is_there(env, monkeypatch):
    calls = _env(env, monkeypatch, omni_models=["claude/claude-opus-5-5", "claude/claude-fable-5", "chatgpt/gpt-6.2-sol"])
    assert _run(env) == []
    assert _state(env) == {"claude-fable-5": {"status": "baseline", "at": _state(env)["claude-fable-5"]["at"]}}
    assert calls["chat"] == [] and env.db.one("SELECT 1 FROM models WHERE id='claude-fable-5'") is None


def test_a_new_model_is_tested_added_and_announced(env, monkeypatch):
    calls = _env(env, monkeypatch, omni_models=["claude/claude-opus-5-5", "chatgpt/gpt-6.2-sol"])
    _run(env)                                                    # baseline: nothing new
    calls["omni"] += ["claude/claude-opus-6", "claude/claude-opus-6-high"]
    lines = _run(env)
    assert len(lines) == 1 and "Claude Opus 6" in lines[0] and "2/2" in lines[0]
    row = dict(env.db.one("SELECT * FROM models WHERE id='claude-opus-6'"))
    src = dict(env.db.one("SELECT * FROM models WHERE id='claude-opus-5-5'"))
    assert row["upstream_name"] == "claude/claude-opus-6" and row["listed"] == 1 and row["family"] == "claude"
    assert row["display_name"] == "Claude Opus 6"
    assert (row["price_in_per_1m"], row["price_out_per_1m"]) == (src["price_in_per_1m"], src["price_out_per_1m"])
    assert {r["kategoriya"]: (r["togri"], r["jami"]) for r in env.db.all(
        "SELECT * FROM benchmark_results WHERE model='claude-opus-6'")} == {"Matematika": (1, 1), "Kod": (1, 1)}
    assert env.db.one("SELECT 1 FROM model_probes WHERE model='claude-opus-6' AND ok=1")
    n = dict(env.db.one("SELECT * FROM notifications ORDER BY id DESC LIMIT 1"))
    assert n["kind"] == "new_model" and n["audience"] == "all" and "Claude Opus 6" in n["title_uz"]
    assert n["created_by"] is None and "Claude Opus 5.5" in n["body_en"]
    assert calls["telegram"] and calls["telegram"][0].startswith("Yangi model qo‘shildi")
    assert _state(env)["claude-opus-6"]["status"] == "added"
    assert _run(env) == []                                       # announced once


def test_a_model_that_does_not_answer_is_not_added_and_retried_later(env, monkeypatch):
    calls = _env(env, monkeypatch, omni_models=["chatgpt/gpt-6.2-sol"])
    _run(env)
    calls["omni"].append("chatgpt/gpt-6.4-sol")
    calls["dead"].add("chatgpt/gpt-6.4-sol")
    lines = _run(env)
    assert len(lines) == 1 and lines[0].startswith("Yangi model topildi, lekin")
    assert env.db.one("SELECT 1 FROM models WHERE id='gpt-6.4-sol'") is None
    assert _state(env)["gpt-6.4-sol"]["status"] == "failed" and _state(env)["gpt-6.4-sol"]["tries"] == 1
    assert _run(env) == [] and calls["telegram"] == [lines[0]]  # not before RETRY_AFTER
    assert env.db.one("SELECT COUNT(*) n FROM notifications")["n"] == 0


def test_a_model_with_no_sibling_to_price_it_is_only_reported(env, monkeypatch):
    calls = _env(env, monkeypatch, omni_models=["claude/claude-opus-5-5"])
    _run(env)
    calls["omni"].append("claude/claude-haiku-6")
    lines = _run(env)
    assert "narxni belgilab bo‘lmadi" in lines[0] and calls["chat"] == []
    assert env.db.one("SELECT 1 FROM models WHERE id='claude-haiku-6'") is None


def test_switched_off_does_nothing(env, monkeypatch):
    _env(env, monkeypatch, omni_models=["claude/claude-opus-6"])
    env.db.set_setting("model_discovery_enabled", "0")
    assert _run(env) == [] and md.STATE_KEY not in env.db.get_settings()


def test_gemini_comes_from_the_pool_list(env, monkeypatch):
    calls = _env(env, monkeypatch, omni_models=[], pool_models=["gemini-3.8-flash"])
    add_model(env, "gemini-3.8-flash", upstream="gemini-3.8-flash", provider="pool")
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='gemini', display_name='Gemini 3.8 Flash' WHERE id='gemini-3.8-flash'")
    _run(env)
    calls["pool"] += ["gemini-4.1-flash", "gemini-4.1-flash-image"]
    lines = _run(env)
    assert len(lines) == 1 and "Gemini 4.1 Flash" in lines[0]
    row = env.db.one("SELECT upstream_name, provider FROM models WHERE id='gemini-4.1-flash'")
    assert row["upstream_name"] == "gemini-4.1-flash" and row["provider"] == "pool"
