"""Hourly speed check: new models without traffic show a measured speed instead of a dash."""
import asyncio

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import model_probe
from .conftest import add_model


def _source(env, *, status=200, statuses=None):
    """`statuses` gives a model its answers in turn; the last one repeats."""
    seen = []
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        seen.append((request.headers.get("authorization"), body))
        code, turns = status, (statuses or {}).get(body["model"])
        if turns:
            code = turns.pop(0) if len(turns) > 1 else turns[0]
        if code != 200:
            return JSONResponse({"error": {"message": "no"}}, status_code=code)
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    env.db.set_setting("omni_base_url", "http://front-tunnel:20128/v1")
    env.db.set_setting("omni_api_key", "omni-key")
    return seen


def _run(env, monkeypatch):
    monkeypatch.setattr(model_probe, "GAP", 0)
    monkeypatch.setattr(model_probe, "RETRY_WAIT", 0)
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


def _next_round(env, *, sparse_hours_ago=0):
    """Let the next round run, as if the hour (and maybe the sparse interval) had passed."""
    env.db.set_setting("last_model_probe_at", "0")
    if sparse_hours_ago:
        at, _, i = env.db.scalar("SELECT value FROM settings WHERE key='probe_sparse_deepseek-web'").partition(":")
        env.db.set_setting("probe_sparse_deepseek-web", f"{int(at) - sparse_hours_ago * 3600}:{i}")


def test_deepseek_web_models_share_one_check_every_six_hours(env, monkeypatch):
    """2026-12-02: six DeepSeek models x 24 rounds were nearly all the traffic their few web
    accounts saw. The group gets one check per six hours, taking its models in turn."""
    seen = _source(env)
    add_model(env, "deepseek-r1", upstream="deepseek-web/deepseek-r1", provider="omni")
    add_model(env, "deepseek-v3.2", upstream="deepseek-web/deepseek-v3.2", provider="omni")
    add_model(env, "deepseek-v4-pro", upstream="deepseek-v4-pro", provider="omni")
    add_model(env, "deepseek-eski", upstream="kiro/deepseek-3.2", provider="omni")
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")

    def checked():
        out = [b["model"] for _, b in seen]
        seen.clear()
        return sorted(out)

    assert _run(env, monkeypatch) == 3
    assert checked() == ["deepseek-web/deepseek-r1", "grok-4.7", "kiro/deepseek-3.2"]
    _next_round(env)
    _run(env, monkeypatch)
    assert checked() == ["grok-4.7", "kiro/deepseek-3.2"]          # within six hours: group skipped
    _next_round(env, sparse_hours_ago=6)
    _run(env, monkeypatch)
    assert checked() == ["deepseek-web/deepseek-v3.2", "grok-4.7", "kiro/deepseek-3.2"]
    _next_round(env, sparse_hours_ago=6)
    _run(env, monkeypatch)
    assert checked() == ["deepseek-v4-pro", "grok-4.7", "kiro/deepseek-3.2"]
    _next_round(env, sparse_hours_ago=6)
    _run(env, monkeypatch)
    assert "deepseek-web/deepseek-r1" in checked()                  # wraps around


def test_sparse_group_covers_only_deepseek_web():
    g = model_probe.sparse_group
    assert g({"upstream_name": "deepseek-web/deepseek-r1"}) == "deepseek-web"
    assert g({"upstream_name": "deepseek-v4-flash"}) == "deepseek-web"
    assert g({"upstream_name": "kiro/deepseek-3.2"}) is None
    assert g({"upstream_name": "maxai/deepseek-v3.2"}) is None
    assert g({"upstream_name": "claude-opus-4-6"}) is None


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


def test_a_failure_that_passes_on_the_second_try_is_not_shown(env, monkeypatch):
    """2026-12-21: one failed name lookup after a VM restart kept a working model red for an hour."""
    seen = _source(env, statuses={"claude-a": [502, 200]})
    for mid in ("claude-a", "claude-b"):
        add_model(env, mid, upstream=mid, provider="omni")
    assert _run(env, monkeypatch) == 2
    assert [b["model"] for _, b in seen] == ["claude-a", "claude-b", "claude-a"]
    rows = env.db.all("SELECT model, ok, error FROM model_probes ORDER BY model")
    assert [(r["model"], r["ok"], r["error"]) for r in rows] == [("claude-a", 1, None), ("claude-b", 1, None)]


def test_a_failure_that_repeats_is_recorded_once(env, monkeypatch):
    seen = _source(env, statuses={"claude-a": [502, 503]})
    add_model(env, "claude-a", upstream="claude-a", provider="omni")
    _run(env, monkeypatch)
    rows = env.db.all("SELECT ok, error FROM model_probes")
    assert len(seen) == 2 and [(r["ok"], r["error"]) for r in rows] == [(0, "HTTP 503")]


def test_a_refusal_of_the_source_is_not_tried_again(env, monkeypatch):
    seen = _source(env, status=429)
    add_model(env, "claude-a", upstream="claude-a", provider="omni")
    _run(env, monkeypatch)
    assert len(seen) == 1 and env.db.one("SELECT error FROM model_probes")["error"] == "HTTP 429"
