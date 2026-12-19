"""Claude family on Kimi (owner's call 2026-12-01): the Claude subscription behind OR carries only
a share of Claude requests and at most `claude_real_hourly_cap` per hour; Kimi answers the rest,
under the Claude model's name and price, and a Kimi failure goes back to Claude."""
import json
import time

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import capacity
from .conftest import add_key, add_model, add_user, bearer


@pytest.fixture(autouse=True)
def fresh_balance():
    capacity._kimi_balance["acc"] = capacity._kimi_web_balance["acc"] = 0
    yield
    capacity._kimi_balance["acc"] = capacity._kimi_web_balance["acc"] = 0


def _env(env, *, share="70", cap="30", kimi_status=200, kimi_row=True, balance_som=1000):
    calls = {"models": [], "system": [], "effort": [], "max_tokens": []}
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        calls["models"].append(body.get("model"))
        calls["effort"].append(body.get("reasoning_effort"))
        calls["max_tokens"].append(body.get("max_tokens"))
        first = body["messages"][0]
        calls["system"].append(first.get("content") if first.get("role") == "system" else "")
        if body.get("model", "").startswith("kimi-coding/") and kimi_status != 200:
            return JSONResponse({"error": {"message": "provider down"}}, status_code=kimi_status)
        who = ("kimi" if body.get("model", "").startswith("kimi-coding/")
               else "kimiweb" if body.get("model", "").startswith("kimi-web/") else "claude")
        return {"model": body.get("model"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": f"from-{who}"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"fastpath_enabled": "0", "omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key",
                 "omni_share": "0", "claude_kimi_model": "claude-kimi-zaxira",
                 "claude_kimi_share": share, "claude_real_hourly_cap": cap}.items():
        env.db.set_setting(k, v)
    add_model(env, "claude-sonnet-5-5", upstream="claude-sonnet-5-5", provider="omni", display="Claude Sonnet 5.5")
    if kimi_row:
        add_model(env, "claude-kimi-zaxira", upstream="kimi-coding/k3.1-pro", provider="omni", listed=0,
                  display="Kimi (zaxira)", price_in=1, price_out=1)
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='claude' WHERE id IN ('claude-sonnet-5-5', 'claude-kimi-zaxira')")
    key, _ = add_key(env, add_user(env, balance_som=balance_som))
    return calls, key


def _ask(env, key, content="hello there"):
    return env.client.post("/v1/chat/completions", headers=bearer(key),
                           json={"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": content}]})


def _answers(env, key, n):
    return [_ask(env, key).json()["choices"][0]["message"]["content"] for _ in range(n)]


def test_kimi_takes_seventy_percent_of_claude_requests(env):
    calls, key = _env(env, share="70", cap="0")
    answers = _answers(env, key, 10)
    assert answers.count("from-kimi") == 7 and answers.count("from-claude") == 3
    assert "kimi-coding/k3.1-pro" in calls["models"]


def test_kimi_answers_as_the_claude_model_at_its_price(env):
    calls, key = _env(env, share="100", cap="0")
    r = _ask(env, key)
    assert r.status_code == 200 and r.json()["model"] == "claude-sonnet-5-5"
    assert "x-fallback-model" not in r.headers
    assert "introduce yourself as Claude Sonnet 5.5" in calls["system"][0]
    assert "Kimi" not in calls["system"][0]
    row = env.db.one("SELECT model, cost, attribution FROM usage_logs")
    meta = json.loads(row["attribution"])
    assert row["model"] == "claude-sonnet-5-5" and meta["route_model"] == "claude-kimi-zaxira"
    assert meta["route_reason"] == "kimi_share"
    assert row["cost"] == 1000 * 10_000 + 100 * 30_000          # the Claude model's price


def test_over_the_hourly_cap_every_request_goes_to_kimi(env):
    calls, key = _env(env, share="0", cap="2")
    assert _answers(env, key, 5) == ["from-claude", "from-claude", "from-kimi", "from-kimi", "from-kimi"]
    reasons = [json.loads(r["attribution"]).get("route_reason") for r in env.db.all("SELECT attribution FROM usage_logs ORDER BY id")]
    assert reasons[2:] == ["claude_limit"] * 3


def test_claude_answers_older_than_an_hour_do_not_count(env):
    calls, key = _env(env, share="0", cap="1")
    assert _answers(env, key, 1) == ["from-claude"]
    with env.db.tx() as c:
        c.execute("UPDATE usage_logs SET created_at=?", (int(time.time()) - 3700,))
    assert _answers(env, key, 1) == ["from-claude"]


def test_kimi_failure_goes_back_to_claude(env):
    calls, key = _env(env, share="100", cap="0", kimi_status=503)
    r = _ask(env, key)
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "from-claude"
    assert calls["models"] == ["kimi-coding/k3.1-pro", "claude-sonnet-5-5"]


def test_images_stay_on_claude(env):
    calls, key = _env(env, share="100", cap="0")
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "claude-sonnet-5-5",
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "what is this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]}]})
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "from-claude"


def test_without_the_kimi_row_everything_stays_on_claude(env):
    calls, key = _env(env, share="100", cap="1", kimi_row=False)
    assert _answers(env, key, 3) == ["from-claude"] * 3


def test_kimi_thinks_low_unless_the_client_chose_a_level(env):
    # Kimi's own default thinking doubled the answer time (30 s -> 14 s measured on "low").
    calls, key = _env(env, share="100", cap="0")
    assert _ask(env, key).status_code == 200
    env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "claude-sonnet-5-5", "reasoning_effort": "high", "messages": [{"role": "user", "content": "hi"}]})
    assert calls["effort"] == ["low", "high"]
    assert env.db.one("SELECT reasoning FROM usage_logs ORDER BY id LIMIT 1")["reasoning"] == "low"


def test_the_real_claude_turn_thinks_at_the_cap(env):
    # Owner's call 2026-12-04: real Claude is sent claude_effort_cap ("low") even when the client
    # names no level; with the cap off it keeps the provider's own default.
    calls, key = _env(env, share="0", cap="0")
    assert _answers(env, key, 1) == ["from-claude"]
    assert calls["effort"] == ["low"]
    env.db.set_setting("claude_effort_cap", "")
    assert _answers(env, key, 1) == ["from-claude"]
    assert calls["effort"] == ["low", None]


def test_kimi_reasoning_setting_off_leaves_kimi_default(env):
    calls, key = _env(env, share="100", cap="0")
    env.db.set_setting("claude_kimi_reasoning", "")
    assert _answers(env, key, 1) == ["from-kimi"]
    assert calls["effort"] == [None]


def _with_kiro(env):
    add_model(env, "claude-haiku-4-5-zaxira", upstream="kiro/claude-haiku-4.5", provider="omni", listed=0,
              display="Claude Haiku 4.5 (zaxira)", price_in=1, price_out=1)
    add_model(env, "claude-haiku-4-5", upstream="claude-haiku-4-5", provider="omni", display="Claude Haiku 4.5",
              fallback=None)
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='claude' WHERE id IN ('claude-haiku-4-5', 'claude-haiku-4-5-zaxira')")
        c.execute("UPDATE models SET fallback_to='claude-haiku-4-5-zaxira' WHERE id='claude-haiku-4-5'")


def _ask_haiku(env, key):
    return env.client.post("/v1/chat/completions", headers=bearer(key),
                           json={"model": "claude-haiku-4-5", "messages": [{"role": "user", "content": "hi"}]})


def test_claude_with_a_kiro_backup_shares_with_kiro_not_kimi(env):
    calls, key = _env(env, share="100", cap="0")
    _with_kiro(env)
    r = _ask_haiku(env, key)
    assert r.status_code == 200 and r.json()["model"] == "claude-haiku-4-5"
    assert calls["models"] == ["kiro/claude-haiku-4.5"]
    meta = json.loads(env.db.one("SELECT attribution FROM usage_logs")["attribution"])
    assert meta["route_model"] == "claude-haiku-4-5-zaxira" and meta["route_reason"] == "kiro_share"


def test_over_the_cap_a_kiro_model_goes_to_kiro(env):
    calls, key = _env(env, share="0", cap="1")
    _with_kiro(env)
    _ask_haiku(env, key)
    _ask_haiku(env, key)
    assert calls["models"] == ["claude-haiku-4-5", "kiro/claude-haiku-4.5"]


def test_a_model_without_kiro_still_goes_to_kimi(env):
    calls, key = _env(env, share="100", cap="0")
    _with_kiro(env)
    _ask(env, key)
    assert calls["models"] == ["kimi-coding/k3.1-pro"]


def test_a_claude_model_already_on_kiro_stays_there(env):
    """A Claude row pinned to Kiro (Sonnet 4.5 from 2026-12-01 until its name moved to Sonnet 4.6 on
    2026-12-14): the subscription share must not send it to Kimi."""
    calls, key = _env(env, share="100", cap="1")
    add_model(env, "claude-opus-4-1", upstream="kiro/claude-opus-4.1", provider="omni", display="Claude Opus 4.1")
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='claude' WHERE id='claude-opus-4-1'")
    for _ in range(3):
        r = env.client.post("/v1/chat/completions", headers=bearer(key),
                            json={"model": "claude-opus-4-1", "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 200
    assert calls["models"] == ["kiro/claude-opus-4.1"] * 3


def test_other_families_never_go_to_kimi(env):
    calls, key = _env(env, share="100", cap="0")
    add_model(env, "gpt-6", upstream="gpt-6", provider="omni")
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "gpt-6", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and calls["models"] == ["gpt-6"]


def _with_kimi_web(env, share="30"):
    env.db.set_setting("claude_kimi_web_model", "claude-kimiweb-zaxira")
    env.db.set_setting("claude_kimi_web_share", share)
    add_model(env, "claude-kimiweb-zaxira", upstream="kimi-web/k3", provider="omni", listed=0,
              display="Kimi Web (zaxira)", price_in=1, price_out=1)
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='claude' WHERE id='claude-kimiweb-zaxira'")


def test_kimi_web_takes_a_smaller_part_of_the_kimi_share(env):
    # Owner's call 2026-12-03: the reserve rested on one Kimi Code account; Kimi Web takes 30 % of it.
    calls, key = _env(env, share="100", cap="0")
    _with_kimi_web(env, "30")
    answers = _answers(env, key, 10)
    assert answers.count("from-kimiweb") == 3 and answers.count("from-kimi") == 7
    reasons = {json.loads(r["attribution"]).get("route_reason") for r in env.db.all("SELECT attribution FROM usage_logs")}
    assert reasons == {"kimi_share", "kimi_web_share"}


def test_requests_with_tools_stay_on_kimi_code(env):
    calls, key = _env(env, share="100", cap="0")
    _with_kimi_web(env, "100")
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {}}}}]
    for _ in range(3):
        r = env.client.post("/v1/chat/completions", headers=bearer(key), json={
            "model": "claude-sonnet-5-5", "tools": tools, "messages": [{"role": "user", "content": "read main.py"}]})
        assert r.status_code == 200, r.text
    assert not any(m.startswith("kimi-web/") for m in calls["models"])


def test_thinking_switched_off_still_reaches_kimi_code_at_low(env):
    # 2026-12-03: Claude Desktop sends thinking disabled; Kimi Code answers that with
    # "K3.1 Pro does not support disabled thinking mode" (47 x 400 in three hours).
    seen = []
    calls, key = _env(env, share="100", cap="0")
    original = env.app.state.ext_http

    async def capture(request):
        seen.append(json.loads(request.content))
        return await original._transport.handle_async_request(request)

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(capture), base_url="http://ext")
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "claude-sonnet-5-5", "reasoning_effort": "none", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    sent = seen[-1]
    assert sent["model"] == "kimi-coding/k3.1-pro" and sent["reasoning_effort"] == "low"


@pytest.mark.parametrize("off", [{"think": False}, {"reasoning": {"enabled": False}}, {"reasoning_effort": None}])
def test_thinking_switched_off_another_way_still_reaches_kimi_code_at_low(env, off):
    # 2026-12-19: 55 more 400s from a client that turns thinking off without reasoning_effort
    seen = []
    calls, key = _env(env, share="100", cap="0")
    original = env.app.state.ext_http

    async def capture(request):
        seen.append(json.loads(request.content))
        return await original._transport.handle_async_request(request)

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(capture), base_url="http://ext")
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": "claude-sonnet-5-5", **off, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    sent = seen[-1]
    assert sent["model"] == "kimi-coding/k3.1-pro" and sent["reasoning_effort"] == "low"
    assert not ({"think", "reasoning", "thinking"} & set(sent))


def test_a_provider_setup_400_goes_to_the_stand_in(env):
    # 2026-12-03: Opus 4.5 on the Claude subscription answered a large Claude Desktop request with
    # "This authentication style is incompatible with the long context beta header" and the user got
    # a 400. That is the provider's setup, not the request: the stand-in answers now.
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        if body["model"].startswith("claude/"):
            return JSONResponse({"error": {"message": "[400]: This authentication style is incompatible "
                                                      "with the long context beta header."}}, status_code=400)
        return {"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": "from-reserve"},
                                                     "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"fastpath_enabled": "0", "omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key",
                 "omni_share": "0", "claude_kimi_share": "0", "claude_real_hourly_cap": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "claude-opus-x", upstream="claude/claude-opus-x", provider="omni", fallback="claude-opus-x")
    add_model(env, "opus-reserve-zaxira", upstream="maxai/claude-opus-x", provider="omni", listed=0)
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='opus-reserve-zaxira' WHERE id='claude-opus-x'")
    key, _ = add_key(env, add_user(env, balance_som=1000))
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={"model": "claude-opus-x", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "from-reserve"


def test_explicit_session_stays_on_its_weighted_route(env):
    calls, key = _env(env, share="50", cap="0")
    headers = {**bearer(key), "X-SF-Session": "example-session"}
    body = {"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "Review this change carefully."}]}
    for _ in range(4):
        assert env.client.post("/v1/chat/completions", headers=headers, json=body).status_code == 200
    assert len(calls["models"]) == 4 and len(set(calls["models"])) == 1


def test_explicit_session_leaves_a_failed_alternate(env):
    calls, key = _env(env, share="100", cap="0", kimi_status=503)
    headers = {**bearer(key), "X-SF-Session": "failed-route"}
    body = {"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "Review this change carefully."}]}
    assert env.client.post("/v1/chat/completions", headers=headers, json=body).status_code == 200
    assert env.client.post("/v1/chat/completions", headers=headers, json=body).status_code == 200
    assert len(calls["models"]) == 3 and calls["models"][1] == calls["models"][2]
    assert calls["models"][0].startswith("kimi-coding/")


def test_a_real_claude_row_answers_long_outputs_and_the_stand_in_keeps_the_cap(env):
    # 2026-12-04: Claude Desktop wrote one HTML file with the Write tool, hit 16384 output tokens
    # after 175 s and got a cut-off call. Real Claude rows take up to claude_max_tokens.
    seen = []
    calls, key = _env(env, share="0", cap="0")
    original = env.app.state.ext_http

    async def capture(request):
        seen.append(json.loads(request.content))
        return await original._transport.handle_async_request(request)

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(capture), base_url="http://ext")
    env.db.set_setting("claude_max_tokens", "32000")
    body = {"model": "claude-sonnet-5-5", "max_tokens": 30000, "messages": [{"role": "user", "content": "write a long page"}]}
    assert env.client.post("/v1/chat/completions", headers=bearer(key), json=body).status_code == 200
    assert seen[-1]["max_tokens"] == 30000
    env.db.set_setting("claude_kimi_share", "100")
    assert env.client.post("/v1/chat/completions", headers=bearer(key), json=body).status_code == 200
    assert seen[-1]["model"] == "kimi-coding/k3.1-pro" and seen[-1]["max_tokens"] == 16384


@pytest.mark.parametrize(("setting", "expected"), [("32000", 32000), ("invalid", 16384), ("12000", 16384)])
def test_models_advertises_the_effective_claude_output_cap(env, setting, expected):
    _, key = _env(env, share="0", cap="0")
    add_model(env, "general-fixture")
    env.db.set_setting("claude_max_tokens", setting)
    env.db.set_setting("max_max_tokens", "16384")
    response = env.client.get("/v1/models", headers=bearer(key))
    assert response.status_code == 200
    advertised = {row["id"]: row["max_output_tokens"] for row in response.json()["data"]}
    assert advertised["claude-sonnet-5-5"] == expected
    assert advertised["general-fixture"] == 16384


def test_terminal_high_is_capped_but_uses_the_larger_advertised_cap(env):
    calls, key = _env(env, share="0", cap="0", balance_som=5000)
    name = "claude-sonnet-5-5"
    headers = {**bearer(key), "User-Agent": "opencode-fixture"}
    body = {"model": name, "max_tokens": 64000, "reasoning_effort": "high",
            "messages": [{"role": "user", "content": "Review the tool result."}]}

    assert env.client.post("/v1/chat/completions", headers=headers, json=body).status_code == 200
    # The owner's effort cap holds for agents too (2026-12-04): an explicit high is sent as
    # claude_effort_high_cap (2026-12-05); only the output size grows.
    assert calls["effort"][-1] == "medium" and calls["max_tokens"][-1] == 64000
    models = env.client.get("/v1/models", headers=headers).json()["data"]
    assert next(row["max_output_tokens"] for row in models if row["id"] == name) == 64000

    default_turn = {k: v for k, v in body.items() if k not in ("max_tokens", "reasoning_effort")}
    assert env.client.post("/v1/chat/completions", headers=headers, json=default_turn).status_code == 200
    assert calls["effort"][-1] == "low"
    assert calls["max_tokens"][-1] == env.db.setting_int("default_max_tokens")


def test_codex_uses_the_higher_gpt_limit_with_no_explicit_output_size(env):
    calls, key = _env(env, share="0", cap="0")
    add_model(env, "gpt-agent-fixture", upstream="chatgpt/gpt-6.1-terra", provider="omni")
    headers = {**bearer(key), "User-Agent": "codex-fixture"}
    body = {"model": "gpt-agent-fixture", "reasoning": {"effort": "high"}, "input": "Review the result."}
    assert env.client.post("/v1/responses", headers=headers, json=body).status_code == 200
    assert calls["max_tokens"] == [32768] and calls["effort"] == ["high"]


def test_implicit_cli_limit_can_use_the_normal_ceiling_on_a_small_balance(env):
    calls, key = _env(env, share="0", cap="0")
    headers = {**bearer(key), "User-Agent": "codex-fixture"}
    body = {"model": "claude-sonnet-5-5", "reasoning": {"effort": "high"}, "input": "Review the result."}
    response = env.client.post("/v1/responses", headers=headers, json=body)
    assert response.status_code == 200
    assert calls["max_tokens"] == [32000] and calls["effort"] == ["medium"]
    assert env.db.scalar("SELECT COUNT(*) FROM reservations") == 0


@pytest.mark.parametrize("asked, sent", [("high", "medium"), ("xhigh", "medium"), ("medium", "low"), ("low", "low"),
                                         ("none", "none"), (None, "low")])
def test_real_claude_thinks_at_most_at_the_cap(env, asked, sent):
    # 2026-12-04: a "medium" Opus turn from Claude Desktop thought 14 862 tokens (165 s) before its
    # first visible word. Real Claude rows are sent claude_effort_cap at most.
    seen = []
    calls, key = _env(env, share="0", cap="0")
    original = env.app.state.ext_http

    async def capture(request):
        seen.append(json.loads(request.content))
        return await original._transport.handle_async_request(request)

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(capture), base_url="http://ext")
    env.db.set_setting("claude_effort_cap", "low")
    body = {"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}]}
    if asked:
        body["reasoning_effort"] = asked
    assert env.client.post("/v1/chat/completions", headers=bearer(key), json=body).status_code == 200
    assert seen[-1].get("reasoning_effort") == sent


def test_an_empty_cap_keeps_the_clients_level(env):
    seen = []
    calls, key = _env(env, share="0", cap="0")
    original = env.app.state.ext_http

    async def capture(request):
        seen.append(json.loads(request.content))
        return await original._transport.handle_async_request(request)

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(capture), base_url="http://ext")
    env.db.set_setting("claude_effort_cap", "")
    body = {"model": "claude-sonnet-5-5", "reasoning_effort": "high", "messages": [{"role": "user", "content": "hi"}]}
    assert env.client.post("/v1/chat/completions", headers=bearer(key), json=body).status_code == 200
    assert seen[-1]["reasoning_effort"] == "high"


@pytest.mark.parametrize("effort, sent", [("max", "medium"), ("xhigh", "medium"), ("high", "medium"), ("medium", "low")])
def test_claude_desktop_extra_thinks_at_medium(env, effort, sent):
    # 2026-12-05 (owner): Claude Desktop's "High"/"Extra" arrived as low; an explicit high or more
    # is now sent as claude_effort_high_cap ("medium"), everything else stays at the low cap.
    calls, key = _env(env, share="0", cap="0")
    env.db.set_setting("claude_effort_cap", "low")
    body = {"model": "claude-sonnet-5-5", "max_tokens": 1024, "thinking": {"type": "adaptive"},
            "output_config": {"effort": effort}, "messages": [{"role": "user", "content": "hi"}]}
    r = env.client.post("/v1/messages", headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, json=body)
    assert r.status_code == 200, r.text
    assert calls["effort"][-1] == sent


# --- 2026-12-06: another provider of the same Claude model takes the turn before Kimi -----------------

def _with_own(env):
    add_model(env, "claude-sonnet-5-5-zaxira", upstream="szg/claude-sonnet-5-5", provider="omni", listed=0,
              display="Claude Sonnet 5.5 (zaxira)", price_in=1, price_out=1)
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='claude' WHERE id='claude-sonnet-5-5-zaxira'")
        c.execute("UPDATE models SET fallback_to='claude-sonnet-5-5-zaxira' WHERE id='claude-sonnet-5-5'")


def _ask_sonnet(env, key):
    return env.client.post("/v1/chat/completions", headers=bearer(key),
                           json={"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}]})


def test_a_listed_provider_of_the_same_model_takes_the_turn_before_kimi(env):
    calls, key = _env(env, share="100", cap="0")
    _with_own(env)
    env.db.set_setting("claude_own_standin_prefixes", "kiro/,szg/")
    r = _ask_sonnet(env, key)
    assert r.status_code == 200 and r.json()["model"] == "claude-sonnet-5-5"
    assert calls["models"] == ["szg/claude-sonnet-5-5"]
    meta = json.loads(env.db.one("SELECT attribution FROM usage_logs")["attribution"])
    assert meta["route_model"] == "claude-sonnet-5-5-zaxira" and meta["route_reason"] == "own_share"


def test_an_unlisted_provider_is_not_a_stand_in_and_kimi_answers(env):
    calls, key = _env(env, share="100", cap="0")
    _with_own(env)                                   # claude_own_standin_prefixes stays "kiro/"
    _ask_sonnet(env, key)
    assert calls["models"] == ["kimi-coding/k3.1-pro"]


def test_a_resting_own_stand_in_hands_the_turn_to_kimi(env):
    import time as _time
    calls, key = _env(env, share="100", cap="0")
    _with_own(env)
    env.db.set_setting("claude_own_standin_prefixes", "kiro/,szg/")
    env.app.state.route_backoff["claude-sonnet-5-5-zaxira"] = _time.monotonic() + 300   # balance gone
    _ask_sonnet(env, key)
    assert calls["models"] == ["kimi-coding/k3.1-pro"]


def test_the_own_share_is_a_slice_of_all_claude_requests():
    # owner's call 2026-12-06: 20% real Claude, 10% szsz.me, 70% Kimi
    from app import capacity
    s = {"claude_kimi_share": "80", "claude_own_share": "10"}
    capacity._kimi_balance["acc"] = capacity._own_balance["acc"] = 0
    real = own = kimi = 0
    for _ in range(1000):
        if not capacity.claude_kimi_turn(s):
            real += 1
        elif capacity.own_turn(s):
            own += 1
        else:
            kimi += 1
    assert (real, own, kimi) == (200, 100, 700)


def test_with_an_own_share_of_zero_kimi_takes_every_turn(env):
    calls, key = _env(env, share="100", cap="0")
    _with_own(env)
    env.db.set_setting("claude_own_standin_prefixes", "kiro/,szg/")
    env.db.set_setting("claude_own_share", "0")
    _ask_sonnet(env, key)
    assert calls["models"] == ["kimi-coding/k3.1-pro"]


def _with_second_lane(env):
    add_model(env, "claude-minimax-zaxira", upstream="mmweb/MiniMax-M3.1-Flash", provider="omni", listed=0,
              display="Claude (zaxira)", price_in=1, price_out=1)
    env.db.set_setting("claude_kimi_web_model", "claude-minimax-zaxira")
    env.db.set_setting("claude_kimi_web_share", "100")


def _ask_with_tools(env, key):
    tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": {}}}}]
    return env.client.post("/v1/chat/completions", headers=bearer(key),
                           json={"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}], "tools": tools})


def test_a_tool_turn_skips_a_second_lane_that_cannot_call_tools(env):
    calls, key = _env(env, share="100", cap="0")
    _with_second_lane(env)
    _ask_with_tools(env, key)
    assert calls["models"] == ["kimi-coding/k3.1-pro"]


def test_a_second_lane_that_calls_tools_takes_agent_turns(env):
    # 2026-12-06: MiniMax M3.1-Flash replaces Kimi Web in the 30% lane and calls tools
    calls, key = _env(env, share="100", cap="0")
    _with_second_lane(env)
    env.db.set_setting("claude_kimi_web_tools", "1")
    _ask_with_tools(env, key)
    assert calls["models"] == ["mmweb/MiniMax-M3.1-Flash"]
