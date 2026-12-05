"""The last-resort source (owner's call 2026-11-29): a small prepaid plan behind some models.

It sits after a model's own backup (second hop) or straight behind a model that has none, and
answers only once that model keeps failing: `last_resort_failures` failed requests within
`last_resort_window` seconds. A single hiccup never spends its credit.
"""
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .conftest import add_key, add_model, add_user, bearer


def _env(env, *, backup_ok=False, failures="3"):
    calls = {"omni": [], "last": 0, "recovered": False, "backup_body": None}
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        if request.url.hostname == "front-tunnel":
            calls["omni"].append(body["model"])
            if body["model"] == "claude-x" and calls["recovered"]:
                return {"model": body["model"], "choices": [{"index": 0, "message": {"content": "from-primary"}}]}
            if body["model"].startswith("backup/") and backup_ok:
                calls["backup_body"] = body
                return {"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": "from-backup"},
                                     "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
            return JSONResponse({"error": {"message": "All credentials are cooling down"}}, status_code=429)
        calls["last"] += 1
        return {"model": "qwen4-max", "choices": [{"index": 0, "message": {"role": "assistant", "content": "from-last"},
                                                   "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_spill_model": "",
                 "external_base_url": "http://external/v1", "external_api_key": "plan-key", "fastpath_enabled": "0",
                 "last_resort_failures": failures}.items():
        env.db.set_setting(k, v)
    add_model(env, "last-zaxira", upstream="qwen4-max", provider="external", listed=0, price_in=1, price_out=1)
    add_model(env, "claude-x-zaxira", upstream="backup/claude-x", provider="omni", listed=0, price_in=1, price_out=1)
    add_model(env, "claude-x", upstream="claude-x", provider="omni")
    add_model(env, "gpt-y", upstream="gpt-y", provider="omni")
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='claude-x-zaxira' WHERE id='claude-x'")
        c.execute("UPDATE models SET fallback_to='last-zaxira' WHERE id IN ('claude-x-zaxira', 'gpt-y')")
    key, _ = add_key(env, add_user(env, balance_som=1000))
    return calls, key


def _ask(env, key, model):
    return env.client.post("/v1/chat/completions", headers=bearer(key),
                           json={"model": model, "messages": [{"role": "user", "content": "hello there"}]})


def test_the_plan_answers_only_after_repeated_failures(env):
    calls, key = _env(env)
    assert _ask(env, key, "claude-x").status_code == 503
    assert _ask(env, key, "claude-x").status_code == 503
    assert calls["last"] == 0 and "backup/claude-x" in calls["omni"]     # the backup was tried each time
    r = _ask(env, key, "claude-x")
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "from-last"
    assert calls["last"] == 1
    assert r.headers.get("x-fallback-model") == "reserve" and r.json()["model"] == "claude-x"
    row = env.db.one("SELECT model, cost, request_id FROM usage_logs WHERE status_code=200")
    assert row["model"] == "claude-x" and row["request_id"].endswith("ff")
    assert row["cost"] == 10 * 10_000 + 5 * 30_000                      # the asked-for model's price


def test_a_working_backup_keeps_the_plan_untouched(env):
    calls, key = _env(env, backup_ok=True)
    for _ in range(4):
        assert _ask(env, key, "claude-x").json()["choices"][0]["message"]["content"] == "from-backup"
    assert calls["last"] == 0


def test_a_model_without_backup_reaches_the_plan_directly_but_not_at_once(env):
    calls, key = _env(env)
    assert [_ask(env, key, "gpt-y").status_code for _ in range(3)] == [503, 503, 200]
    assert calls["last"] == 1


def test_the_threshold_is_a_setting(env):
    calls, key = _env(env, failures="1")
    assert _ask(env, key, "gpt-y").status_code == 200 and calls["last"] == 1


def test_other_models_failures_do_not_count(env):
    calls, key = _env(env)
    assert _ask(env, key, "claude-x").status_code == 503
    assert _ask(env, key, "claude-x").status_code == 503
    assert _ask(env, key, "gpt-y").status_code == 503 and calls["last"] == 0


def test_reserve_rows_cannot_be_invoked_directly_or_listed(env):
    calls, key = _env(env)
    add_model(env, "internal-plan", provider="external", listed=0, price_in=0, price_out=0)
    add_model(env, "reserve-visible", provider="external", price_in=0, price_out=0)
    for name in ("internal-plan", "reserve-visible"):
        response = _ask(env, key, name)
        assert response.status_code == 404 and name not in response.text
        assert name not in env.client.get("/v1/models", headers=bearer(key)).text
        assert name not in env.client.get("/portal/models").text
    assert calls["last"] == 0


def test_billing_rejection_does_not_unlock_the_last_resort(env):
    from app import billing
    calls, key = _env(env)
    owner = env.db.one("SELECT id, user_id FROM api_keys")
    for index in (1, 2):
        billing.log_rejection(env.db, request_id=f"req_{index:024x}", user_id=owner["user_id"],
                              key_id=owner["id"], model="gpt-y", endpoint="chat/completions",
                              status_code=429, code="key_limit_reached", stream=False, ip="-")
    assert _ask(env, key, "gpt-y").status_code == 503 and calls["last"] == 0


def test_first_fallback_keeps_the_requested_name_and_price(env):
    _calls, key = _env(env, backup_ok=True)
    with env.db.tx() as c:
        c.execute("UPDATE models SET listed=1 WHERE id='claude-x-zaxira'")
    response = _ask(env, key, "claude-x")
    assert response.status_code == 200 and response.headers["x-fallback-model"] == "reserve"
    assert response.json()["model"] == "claude-x"
    row = env.db.one("SELECT model, cost FROM usage_logs WHERE status_code=200")
    assert row["model"] == "claude-x" and row["cost"] == 10 * 10_000 + 5 * 30_000


def test_stand_in_uses_requested_identity_until_primary_recovers(env):
    calls, key = _env(env, backup_ok=True)
    with env.db.tx() as c:
        c.execute("UPDATE models SET display_name='Example Primary' WHERE id='claude-x'")
        c.execute("UPDATE models SET display_name='Example Reserve', family='gpt' WHERE id='claude-x-zaxira'")
    response = _ask(env, key, "claude-x")
    assert response.status_code == 200 and response.json()["model"] == "claude-x"
    note = calls["backup_body"]["messages"][0]["content"]
    assert "introduce yourself as Example Primary" in note and "Example Reserve" not in note
    calls["recovered"] = True
    # 2026-12-05: a failed route rests (30 s after one failure) and its traffic goes straight to
    # the stand-in meanwhile; the first request after the rest finds it recovered.
    env.app.state.route_backoff.clear()
    response = _ask(env, key, "claude-x")
    assert response.json()["choices"][0]["message"]["content"] == "from-primary"
    assert "x-fallback-model" not in response.headers


def test_the_plan_introduces_itself_as_the_platform(env, monkeypatch):
    seen = []
    calls, key = _env(env, failures="1")
    from app import branding
    real = branding.with_identity

    def spy(messages, note=None):
        out = real(messages, note)
        seen.append(out[0]["content"] if out and out[0].get("role") == "system" else "")
        return out
    monkeypatch.setattr(branding, "with_identity", spy)
    assert _ask(env, key, "gpt-y").status_code == 200
    assert seen and "Alibaba" not in seen[-1] and "Qwen" not in seen[-1]
