"""Hourly speed check: new models without traffic show a measured speed instead of a dash."""
import asyncio

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import model_probe
from .conftest import add_model


def _source(env, *, status=200):
    seen = []
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        seen.append((request.headers.get("authorization"), body))
        if status != 200:
            return JSONResponse({"error": {"message": "no"}}, status_code=status)
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    env.db.set_setting("omni_base_url", "http://front-tunnel:20128/v1")
    env.db.set_setting("omni_api_key", "omni-key")
    return seen


def _run(env, monkeypatch):
    monkeypatch.setattr(model_probe, "GAP", 0)
    return asyncio.run(model_probe.probe_once(env.app))


def test_only_listed_models_of_the_second_source_are_checked(env, monkeypatch):
    seen = _source(env)
    add_model(env, "claude-opus-4-6", upstream="claude-opus-4-6", provider="omni")
    add_model(env, "claude-opus-4-6-zaxira", upstream="backup/claude-opus-4-6", provider="omni", listed=0)
    add_model(env, "reserve-accidentally-listed", provider="omni")
    add_model(env, "sable-3.5", upstream="gemini", provider="cluster")
    assert "reserve-accidentally-listed" not in env.client.get("/portal/status/models").text
    assert _run(env, monkeypatch) == 1
    assert [b["model"] for _, b in seen] == ["claude-opus-4-6"]
    assert seen[0][0] == "Bearer omni-key" and seen[0][1]["max_tokens"] <= 16


def test_catalog_shows_the_check_when_there_is_no_traffic(env, monkeypatch):
    _source(env)
    add_model(env, "claude-opus-4-6", upstream="claude-opus-4-6", provider="omni")
    _run(env, monkeypatch)
    items = {m["id"]: m for m in env.client.get("/portal/models").json()["items"]}
    measured = items["claude-opus-4-6"]["measured"]
    assert measured["source"] == "probe" and measured["typical_latency_ms"] >= 0 and measured["samples"] == 1


def test_a_failed_check_is_recorded_but_shows_no_speed(env, monkeypatch):
    _source(env, status=401)
    add_model(env, "gpt-6-astra", upstream="gpt-6-astra", provider="omni")
    _run(env, monkeypatch)
    row = env.db.one("SELECT ok, latency_ms, error FROM model_probes WHERE model='gpt-6-astra'")
    assert row["ok"] == 0 and row["latency_ms"] is None and row["error"] == "HTTP 401"
    assert model_probe.speed(env.db, "gpt-6-astra") is None


def test_nothing_runs_without_the_second_source(env, monkeypatch):
    add_model(env, "claude-opus-4-6", upstream="claude-opus-4-6", provider="omni")
    assert _run(env, monkeypatch) == 0


def test_duplicate_workers_do_not_probe_again_within_the_hour(env, monkeypatch):
    seen = _source(env)
    add_model(env, "release-probe", provider="omni")
    assert _run(env, monkeypatch) == 1
    assert _run(env, monkeypatch) == 0
    assert len(seen) == 1


def _all_fail(env, monkeypatch, *, internet):
    from app import channels
    monkeypatch.setitem(channels._cache, "data", None)
    _source(env, status=502)
    for mid in ("claude-a", "claude-b", "claude-c"):
        add_model(env, mid, upstream=mid, provider="omni")

    async def up(app):
        return internet
    monkeypatch.setattr(model_probe, "_internet_up", up)
    _run(env, monkeypatch)
    return env.client.get("/portal/status/channels").json()


def test_a_round_without_internet_is_kept_but_not_counted(env, monkeypatch):
    """2026-12-01: the office link was down for nine hours and every model showed red hours."""
    body = _all_fail(env, monkeypatch, internet=False)
    rows = env.db.all("SELECT ok, error FROM model_probes")
    assert len(rows) == 3 and {r["error"] for r in rows} == {model_probe.LOCAL_OUTAGE}
    card = next(c for g in body["groups"] for c in g["items"] if c["id"] == "claude-a")
    assert card["history"][-1] == "none" and card["uptime"]["7"] is None


def test_a_round_that_fails_with_internet_up_is_a_real_failure(env, monkeypatch):
    body = _all_fail(env, monkeypatch, internet=True)
    card = next(c for g in body["groups"] for c in g["items"] if c["id"] == "claude-a")
    assert card["history"][-1] == "fail" and card["uptime"]["7"] == 0
