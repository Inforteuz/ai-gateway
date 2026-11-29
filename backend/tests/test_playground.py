"""API playground in the panel: session-authenticated, paid from the user's own balance."""
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from .conftest import CSRF, add_key, add_model, add_user, bearer, wallet


def _upstream(env):
    seen = []
    fake = FastAPI()

    @fake.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        seen.append(body)
        if body.get("stream"):
            async def gen():
                yield 'data: {"choices":[{"index":0,"delta":{"content":"Salom"}}]}\n\n'
                yield 'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
                yield 'data: {"choices":[],"usage":{"prompt_tokens":1000,"completion_tokens":100}}\n\n'
                yield "data: [DONE]\n\n"
            return StreamingResponse(gen(), media_type="text/event-stream")
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": "Salom"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake), base_url="http://gemini-pool")
    for k, v in {"pool_base_url": "http://gemini-pool:8088/v1", "pool_api_key": "t", "pool_spill_model": ""}.items():
        env.db.set_setting(k, v)
    add_model(env, "play-model", upstream="up", provider="pool")
    add_model(env, "hidden-model", upstream="up", provider="pool", listed=0)
    return seen


def _login(env, email="p@test.uz", balance_som=1000):
    uid = add_user(env, email, balance_som=balance_som)
    r = env.client.post("/portal/auth/login", json={"email": email, "password": "parol-12345"}, headers=CSRF)
    assert r.status_code == 200, r.text
    return uid


def _ask(env, **over):
    body = {"model": "play-model", "messages": [{"role": "user", "content": "salom"}], "stream": False, **over}
    return env.client.post("/portal/playground/chat", json=body, headers=CSRF)


def test_playground_answers_and_charges_the_users_balance(env):
    _upstream(env)
    uid = _login(env)
    before = wallet(env, uid)
    r = _ask(env)
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "Salom"
    rid = r.headers["x-request-id"]
    row = env.db.one("SELECT u.cost, k.kind, k.name FROM usage_logs u JOIN api_keys k ON k.id=u.key_id WHERE u.request_id=?", (rid,))
    assert row["kind"] == "playground" and row["name"] == "Playground" and row["cost"] > 0
    assert wallet(env, uid) == (before[0] - row["cost"], 0)
    rec = env.client.get(f"/portal/playground/receipt/{rid}").json()
    assert rec["ready"] and rec["cost"] == row["cost"] and rec["prompt_tokens"] == 1000 and rec["balance"] == wallet(env, uid)[0]


@pytest.mark.parametrize("model, provider, upstream", [
    ("claude-sonnet-4-6", "omni", "claude/claude-sonnet-4-6"),
    ("gpt-6-2-sol", "omni", "chatgpt/gpt-6.2-sol"),
    ("grok-4-7", "omni", "grok-4.7"),
    ("gemini-3-5-flash", "pool", "gemini-3.5-flash"),
])
def test_vision_catalog_and_playground_send_the_inline_image(env, model, provider, upstream):
    seen = _upstream(env)
    uid = _login(env)
    raw_key, _ = add_key(env, uid)
    env.db.set_setting("omni_base_url", "https://router.example/v1")
    env.db.set_setting("omni_api_key", "fixture")
    add_model(env, model, provider=provider, upstream=upstream)
    portal = env.client.get("/portal/models").json()["items"]
    public = env.client.get("/v1/models", headers=bearer(raw_key)).json()["data"]
    assert all(next(item for item in rows if item["id"] == model)["capabilities"]["vision"]
               for rows in (portal, public))

    content = [{"type": "text", "text": "Describe the image."},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]
    messages = [{"role": "user", "content": content}]
    response = _ask(env, model=model, messages=messages)
    assert response.status_code == 200 and response.json()["model"] == model
    assert seen[-1]["model"] == upstream and seen[-1]["messages"][-1]["content"] == content
    assert env.client.get("/portal/playground/receipt/" + response.headers["x-request-id"]).json()["cost"] > 0

    assert _ask(env, messages=messages).json()["error"]["code"] == "unsupported_feature"
    assert _ask(env, model=model, messages=messages * 2).json()["error"]["code"] == "invalid_image"
    assert len(seen) == 1


def test_stream_and_one_key_per_user(env):
    seen = _upstream(env)
    _login(env)
    r = _ask(env, stream=True)
    assert r.status_code == 200 and "Salom" in r.text
    assert seen[-1]["stream"] is True and seen[-1]["stream_options"] == {"include_usage": True}
    _ask(env)
    assert env.db.scalar("SELECT COUNT(*) FROM api_keys WHERE kind='playground'") == 1


def test_needs_a_session_and_the_csrf_header(env):
    _upstream(env)
    body = {"model": "play-model", "messages": [{"role": "user", "content": "x"}]}
    assert env.client.post("/portal/playground/chat", json=body, headers=CSRF).status_code == 401
    _login(env)
    assert env.client.post("/portal/playground/chat", json=body).status_code == 403


def test_playground_key_is_hidden_and_unusable_outside(env):
    _upstream(env)
    uid = _login(env)
    _ask(env)
    assert env.client.get("/portal/keys").json()["items"] == []
    assert env.client.get("/portal/account/summary").json()["active_keys"] == 0
    kid = env.db.scalar("SELECT id FROM api_keys WHERE kind='playground'")
    assert env.client.post(f"/portal/keys/{kid}/revoke", headers=CSRF).status_code == 404
    assert env.client.get(f"/portal/keys/{kid}/reveal").status_code == 404
    # A header cannot pick the playground key; only a real API key authenticates /v1
    r = env.client.post("/v1/chat/completions", headers={"Authorization": "Bearer sk-sf-nothing-at-all", "X-Playground-Key": str(kid)},
                        json={"model": "play-model", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 401
    key, _ = add_key(env, uid)
    assert env.client.post("/v1/chat/completions", headers=bearer(key),
                           json={"model": "play-model", "messages": [{"role": "user", "content": "x"}]}).status_code == 200


def test_body_is_narrow(env):
    seen = _upstream(env)
    _login(env)
    assert _ask(env, model="hidden-model").status_code == 404
    assert _ask(env, model="no-such").status_code == 404
    assert _ask(env, messages=[{"role": "tool", "content": "x"}]).status_code == 422
    assert _ask(env, messages=[{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]).status_code == 400
    assert _ask(env, max_tokens=100_000).status_code == 422
    assert _ask(env, messages=[{"role": "user", "content": "x" * 31_000}, {"role": "assistant", "content": "y" * 31_000},
                               {"role": "user", "content": "z"}]).status_code == 413
    r = _ask(env, tools=[{"type": "function", "function": {"name": "x"}}])
    assert r.status_code == 200 and "tools" not in seen[-1]    # unknown fields are dropped, never forwarded


def test_empty_balance_is_refused(env):
    _upstream(env)
    _login(env, balance_som=0)
    r = _ask(env)
    assert r.status_code == 402, r.text


def test_receipt_only_reads_own_rows(env):
    _upstream(env)
    _login(env)
    rid = _ask(env).headers["x-request-id"]
    env.client.post("/portal/auth/logout", headers=CSRF)
    _login(env, "other@test.uz")
    assert env.client.get(f"/portal/playground/receipt/{rid}").json() == {"ready": False}
    assert env.client.get("/portal/playground/receipt/not-an-id").status_code == 400


# --- video tab ---------------------------------------------------------------------------------------------
def test_playground_video_job_uses_the_session_and_the_users_balance(env):
    import base64
    from fastapi import FastAPI
    from app import catalog, videos
    assert catalog.VIDEO_UPSTREAMS == videos.VIDEO_UPSTREAMS
    clip = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 32
    cl = FastAPI()

    @cl.post("/v1/videos/generations")
    async def gen():
        return {"model": "flow", "data": [{"b64_mp4": base64.b64encode(clip).decode(), "mime_type": "video/mp4",
                                           "seconds": 8, "size": "1280x720"}]}
    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cl), base_url="http://cluster")
    env.db.set_setting("cluster_base_url", "http://cluster/v1")
    add_model(env, "vid-1", upstream="flow", provider="cluster", price_in=0, price_out=5_000 * 1_000_000)
    uid = _login(env, balance_som=20_000)
    item = next(m for m in env.client.get("/portal/models").json()["items"] if m["id"] == "vid-1")
    assert item["capabilities"]["video_generation"] is True
    assert env.client.post("/portal/playground/videos", json={"model": "vid-1", "prompt": "x"}).status_code == 403   # CSRF
    r = env.client.post("/portal/playground/videos", headers=CSRF, json={"model": "vid-1", "prompt": "a kitten"})
    assert r.status_code == 200, r.text
    vid = r.json()["id"]
    import time
    for _ in range(100):
        st = env.client.get(f"/portal/playground/videos/{vid}").json()["status"]
        if st in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert st == "completed"
    assert env.client.get(f"/portal/playground/videos/{vid}/content").content == clip
    row = env.db.one("SELECT k.kind FROM video_jobs j JOIN api_keys k ON k.id=j.key_id WHERE j.id=?", (vid,))
    assert row["kind"] == "playground"
    assert wallet(env, uid)[0] == (20_000 - 5_000) * 1_000_000


def test_playground_image_is_paid_from_the_balance(env):
    import base64
    from fastapi import FastAPI
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    cl = FastAPI()

    @cl.post("/v1/images/generations")
    async def gen(request: Request):
        body = await request.json()
        assert body["n"] == 1 and body["prompt"] == "a red fox"
        return {"created": 1, "data": [{"b64_json": base64.b64encode(png).decode(), "mime_type": "image/png"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 1000}}
    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cl), base_url="http://cluster")
    env.db.set_setting("cluster_base_url", "http://cluster/v1")
    env.db.set_setting("fastpath_enabled", "0")
    add_model(env, "img-1", upstream="gemini", provider="cluster")
    uid = _login(env)
    before = wallet(env, uid)[0]
    r = env.client.post("/portal/playground/images", headers=CSRF, json={"model": "img-1", "prompt": "a red fox"})
    assert r.status_code == 200, r.text
    assert base64.b64decode(r.json()["data"][0]["b64_json"]) == png
    rid = r.headers["x-request-id"]
    rec = env.client.get(f"/portal/playground/receipt/{rid}").json()
    assert rec["ready"] and rec["cost"] > 0 and wallet(env, uid)[0] == before - rec["cost"]
    assert env.client.post("/portal/playground/images", headers=CSRF, json={"model": "nope", "prompt": "x"}).status_code == 404


def test_playground_img2img_goes_to_edits_with_the_picture_and_size(env):
    # img2img (2026-11-20): an uploaded picture turns the request into /v1/images/edits
    import base64
    from fastapi import FastAPI
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    src = "data:image/png;base64," + base64.b64encode(png).decode()
    seen = []
    cl = FastAPI()

    @cl.post("/v1/images/edits")
    async def edit(request: Request):
        seen.append(await request.json())
        return {"created": 1, "data": [{"b64_json": base64.b64encode(png).decode(), "mime_type": "image/png"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 1000}}
    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cl), base_url="http://cluster")
    env.db.set_setting("cluster_base_url", "http://cluster/v1")
    env.db.set_setting("fastpath_enabled", "0")
    add_model(env, "img-1", upstream="gemini", provider="cluster")
    _login(env)
    r = env.client.post("/portal/playground/images", headers=CSRF,
                        json={"model": "img-1", "prompt": "make the sky red", "size": "1792x1024", "image": src})
    assert r.status_code == 200, r.text
    assert seen[-1]["image"] == [src] and seen[-1]["prompt"] == "make the sky red" and seen[-1]["size"] == "1792x1024"
    bad = env.client.post("/portal/playground/images", headers=CSRF,
                          json={"model": "img-1", "prompt": "x", "image": "data:text/html;base64,PGI+"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_image"
    assert env.client.post("/portal/playground/images", headers=CSRF,
                           json={"model": "img-1", "prompt": "x", "size": "999x999"}).status_code == 422
