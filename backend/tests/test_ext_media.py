"""Pictures and clips from the external source's native media API (app/ext_media.py).

The source is a fake FastAPI app behind httpx.ASGITransport: the native picture route answers
with a link to its file store, the clip route starts a task that the poll route finishes.
"""
import asyncio
import base64
import socket

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from cluster import attachments
from app.common import ApiError

from app import catalog, ext_media, gateway
from .conftest import SOM, add_key, add_model, add_user, bearer, wallet
from .test_videos import run_one

PNG = b"\x89PNG\r\n\x1a\n" + b"\x07" * 64
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x02" * 64
PICTURE = 1_000_000 * SOM        # price_out_per_1m; one picture = IMAGE_USAGE_TOKENS of it
CLIP = 10_000 * SOM              # one clip = price_out_per_1m


@pytest.fixture
def source(env, monkeypatch):
    state = {"pictures": [], "clips": [], "polls": 0, "mode": "ok"}
    app = FastAPI()

    @app.post(ext_media.IMAGE_PATH)
    async def picture(request: Request):
        state["pictures"].append({"body": await request.json(), "auth": request.headers.get("authorization")})
        if state["mode"] == "429":
            return JSONResponse({"code": "Throttling", "message": "quota"}, status_code=429)
        if state["mode"] == "face":
            return JSONResponse({"code": "FaceDetectionSuspect", "message": "real human faces"}, status_code=400)
        if state["mode"] == "empty":
            return {"output": {"choices": [{"message": {"content": []}}]}}
        n = state["pictures"][-1]["body"]["parameters"]["n"]
        return {"output": {"choices": [{"message": {"content": [{"image": "https://files.example/p.png"}] * n}}]}}

    @app.post(ext_media.VIDEO_PATH)
    async def clip(request: Request):
        state["clips"].append({"body": await request.json(), "async": request.headers.get("x-dashscope-async")})
        task_id = "../other" if state["mode"] == "invalid-id" else "task-1"
        return {"output": {"task_id": task_id, "task_status": "PENDING"}}

    @app.get(ext_media.TASK_PATH + "{task_id}")
    async def poll(task_id: str):
        state["polls"] += 1
        if state["mode"] == "clip-fails":
            return {"output": {"task_status": "FAILED", "code": "DataInspectionFailed"}}
        if state["polls"] < 2:
            return {"output": {"task_status": "RUNNING"}}
        return {"output": {"task_status": "SUCCEEDED", "video_url": "https://files.example/c.mp4"}}

    files = {"/p.png": (PNG, "image/png"), "/c.mp4": (MP4, "video/mp4")}
    monkeypatch.setattr(ext_media, "_fetch_public", lambda url, limit, timeout: files[httpx.URL(url).path])

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://external")
    env.db.set_setting("external_base_url", "https://plan.example/compatible-mode/v1")
    env.db.set_setting("external_api_key", "plan-key")
    monkeypatch.setattr(ext_media, "POLL_EVERY", 0.01)
    add_model(env, "image-x", upstream="wan2.7-image-pro", provider="external", price_in=0, price_out=PICTURE)
    add_model(env, "clip-x", upstream="wan3.0-video", provider="external", price_in=0, price_out=CLIP)
    return state


def test_result_download_rejects_a_host_resolving_to_loopback(monkeypatch):
    def resolve(*args, **kwargs):
        addr = socket.inet_ntoa(bytes((127, 0, 0, 1)))
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (addr, 443))]

    def connect(*args, **kwargs):
        pytest.fail("A result download must not connect to a loopback address")

    monkeypatch.setattr(attachments.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(attachments.socket, "create_connection", connect)
    with pytest.raises(ApiError) as exc:
        asyncio.run(ext_media._download("https://files.example/p.png?signature=example"))
    assert exc.value.code == "upstream_failed"


def test_video_task_id_cannot_change_the_poll_path(env, source):
    source["mode"] = "invalid-id"
    with pytest.raises(ApiError) as exc:
        asyncio.run(ext_media.render_video(env.app.state.ext_http, env.db.get_settings(),
                                           "wan3.0-video", "a paper boat", "1280x720"))
    assert exc.value.code == "upstream_failed"
    assert source["polls"] == 0


def test_the_sets_match_the_catalog():
    assert catalog.EXT_IMAGE_UPSTREAMS == ext_media.IMAGE_UPSTREAMS
    assert catalog.EXT_VIDEO_UPSTREAMS == ext_media.VIDEO_UPSTREAMS
    assert set(catalog.EXT_VIDEO_IMAGE) == set(ext_media.VIDEO_MEDIA) <= ext_media.VIDEO_UPSTREAMS


def test_a_picture_comes_back_as_bytes_and_is_billed_per_picture(env, source):
    uid = add_user(env, balance_som=5_000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/images/generations", headers=bearer(key),
                        json={"model": "image-x", "prompt": "a red apple", "size": "1536x1024", "n": 2, "max_tokens": 1})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert len(data) == 2 and all(base64.b64decode(p["b64_json"]) == PNG for p in data)
    assert "files.example" not in r.text and "url" not in data[0]          # the source's store stays hidden
    sent = source["pictures"][0]
    assert sent["auth"] == "Bearer plan-key"
    assert sent["body"]["model"] == "wan2.7-image-pro"
    assert sent["body"]["parameters"] == {"size": "1536*1024", "n": 2, "watermark": False}
    row = env.db.one("SELECT model, completion_tokens, cost FROM usage_logs WHERE user_id=?", (uid,))
    assert row["model"] == "image-x" and row["completion_tokens"] == 2 * gateway.IMAGE_USAGE_TOKENS
    assert row["cost"] >= 2 * gateway.IMAGE_USAGE_TOKENS * PICTURE // 1_000_000
    assert wallet(env, uid)[1] == 0                                          # nothing left on hold


def test_picture_batch_above_download_budget_is_free(env, source, monkeypatch):
    monkeypatch.setattr(ext_media, "MAX_IMAGE_TOTAL_BYTES", len(PNG) + 1)
    uid = add_user(env, balance_som=5_000)
    key, _ = add_key(env, uid)
    response = env.client.post("/v1/images/generations", headers=bearer(key),
                               json={"model": "image-x", "prompt": "a leaf", "n": 2})
    assert response.status_code == 502 and response.json()["error"]["code"] == "upstream_failed"
    assert wallet(env, uid) == (5_000 * SOM, 0)


def test_a_picture_model_takes_only_picture_requests(env, source):
    key, _ = add_key(env, add_user(env, balance_som=5_000))
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "image-x", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "unsupported_endpoint"
    r = env.client.post("/v1/images/generations", headers=bearer(key),
                        json={"model": "image-x", "prompt": "x", "size": "333x777"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_size"
    r = env.client.post("/v1/images/generations", headers=bearer(key), json={"model": "image-x", "prompt": "x", "n": 9})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_n"
    assert source["pictures"] == []


class _DropsFirstConnect(httpx.AsyncBaseTransport):
    """The first request never connects (a failed DNS lookup); the rest reach the fake source."""
    def __init__(self, inner, drops=1):
        self.inner, self.drops = inner, drops

    async def handle_async_request(self, request):
        if self.drops:
            self.drops -= 1
            raise httpx.ConnectError("[Errno -3] Temporary failure in name resolution", request=request)
        return await self.inner.handle_async_request(request)


@pytest.mark.parametrize("drops, status", [(1, 200), (2, 503)])
def test_a_picture_that_never_connected_is_tried_once_more(env, source, monkeypatch, drops, status):
    monkeypatch.setattr(ext_media, "CONNECT_RETRY_PAUSE", 0)
    inner = env.app.state.ext_http._transport
    env.app.state.ext_http = httpx.AsyncClient(transport=_DropsFirstConnect(inner, drops), base_url="http://external")
    uid = add_user(env, balance_som=5_000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/images/generations", headers=bearer(key), json={"model": "image-x", "prompt": "x"})
    assert r.status_code == status, r.text
    assert len(source["pictures"]) == (1 if status == 200 else 0)          # drawn once, never twice
    if status != 200:
        assert r.json()["error"]["code"] == "model_offline" and wallet(env, uid) == (5_000 * SOM, 0)


@pytest.mark.parametrize("mode, status, code", [("429", 503, "model_busy"), ("empty", 502, "generation_failed"),
                                               ("face", 400, "face_rejected")])
def test_a_failed_picture_charges_nothing(env, source, mode, status, code):
    source["mode"] = mode
    uid = add_user(env, balance_som=5_000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/images/generations", headers=bearer(key), json={"model": "image-x", "prompt": "x"})
    assert r.status_code == status and r.json()["error"]["code"] == code
    assert wallet(env, uid) == (5_000 * SOM, 0)
    # 2026-12-03: a refused prompt (a real person's face) was logged as 500 internal_error,
    # so monitoring counted the client's prompt as a platform fault.
    row = env.db.one("SELECT status_code, error FROM usage_logs WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,))
    assert (row["status_code"], row["error"]) == (status, "no_image" if mode == "empty" else code)


def test_a_clip_is_rendered_through_a_task_and_charged_once(env, source):
    uid = add_user(env, balance_som=20_000)
    key, _ = add_key(env, uid)
    env.db.set_setting("video_max_concurrent", "0")       # the test drives the job itself
    r = env.client.post("/v1/videos", headers=bearer(key), json={"model": "clip-x", "prompt": "a paper boat"})
    assert r.status_code == 200, r.text
    vid = r.json()["id"]
    assert r.json()["seconds"] == "5"
    run_one(env)
    assert source["clips"][0]["async"] == "enable"
    assert source["clips"][0]["body"]["parameters"] == {"resolution": "720P", "duration": 5, "ratio": "16:9",
                                                        "watermark": False}
    v = env.client.get(f"/v1/videos/{vid}", headers=bearer(key)).json()
    assert v["status"] == "completed", v
    c = env.client.get(f"/v1/videos/{vid}/content", headers=bearer(key))
    assert c.status_code == 200 and c.content == MP4
    assert wallet(env, uid) == (20_000 * SOM - CLIP, 0)


def test_a_failed_clip_releases_the_hold(env, source):
    source["mode"] = "clip-fails"
    uid = add_user(env, balance_som=20_000)
    key, _ = add_key(env, uid)
    env.db.set_setting("video_max_concurrent", "0")
    vid = env.client.post("/v1/videos", headers=bearer(key), json={"model": "clip-x", "prompt": "x"}).json()["id"]
    run_one(env)
    assert env.client.get(f"/v1/videos/{vid}", headers=bearer(key)).json()["status"] == "failed"
    assert wallet(env, uid) == (20_000 * SOM, 0)


def test_the_clip_model_has_a_fixed_shape(env, source):
    key, _ = add_key(env, add_user(env, balance_som=20_000))
    for extra, code in (({"seconds": "8"}, "invalid_seconds"), ({"size": "1920x1080"}, "invalid_size"),
                        ({"input_reference": "data:image/png;base64," + base64.b64encode(PNG).decode()},
                         "unsupported_feature")):
        r = env.client.post("/v1/videos", headers=bearer(key), json={"model": "clip-x", "prompt": "x", **extra})
        assert r.status_code == 400 and r.json()["error"]["code"] == code, (extra, r.text)
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "clip-x", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "unsupported_endpoint"


def test_the_catalog_describes_them_as_media(env, source):
    caps = {m["id"]: m["capabilities"] for m in env.client.get("/portal/models").json()["items"]}
    assert caps["image-x"]["image_only"] and caps["image-x"]["image_generation"]
    assert caps["clip-x"]["video_generation"] and caps["clip-x"]["video_seconds"] == 5


PNG_URI = "data:image/png;base64," + base64.b64encode(PNG).decode()


@pytest.mark.parametrize("upstream, media_type", [("happyhorse-1.1-i2v", "first_frame"),
                                                  ("happyhorse-1.1-r2v", "reference_image")])
def test_a_picture_clip_sends_the_clients_picture_inline(env, source, upstream, media_type):
    add_model(env, "clip-img", upstream=upstream, provider="external", price_in=0, price_out=CLIP)
    uid = add_user(env, balance_som=20_000)
    key, _ = add_key(env, uid)
    env.db.set_setting("video_max_concurrent", "0")
    r = env.client.post("/v1/videos", headers=bearer(key),
                        json={"model": "clip-img", "prompt": "the boat sails away", "input_reference": PNG_URI})
    assert r.status_code == 200, r.text
    run_one(env)
    body = source["clips"][0]["body"]
    assert body["model"] == upstream
    assert body["input"] == {"prompt": "the boat sails away", "media": [{"type": media_type, "url": PNG_URI}]}
    assert env.client.get(f"/v1/videos/{r.json()['id']}", headers=bearer(key)).json()["status"] == "completed"
    assert wallet(env, uid) == (20_000 * SOM - CLIP, 0)


def test_a_picture_clip_needs_the_picture(env, source):
    add_model(env, "clip-img", upstream="happyhorse-1.1-i2v", provider="external", price_in=0, price_out=CLIP)
    uid = add_user(env, balance_som=20_000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/videos", headers=bearer(key), json={"model": "clip-img", "prompt": "x"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "image_required", r.text
    assert source["clips"] == [] and wallet(env, uid) == (20_000 * SOM, 0)
    with pytest.raises(ApiError) as exc:      # and the renderer refuses one without it too
        asyncio.run(ext_media.render_video(env.app.state.ext_http, env.db.get_settings(),
                                           "happyhorse-1.1-r2v", "x", "1280x720"))
    assert exc.value.code == "image_required" and source["clips"] == []


def test_a_text_clip_sends_no_media(env, source):
    asyncio.run(ext_media.render_video(env.app.state.ext_http, env.db.get_settings(),
                                       "happyhorse-1.1-t2v", "x", "720x1280", PNG_URI))
    assert source["clips"][0]["body"]["input"] == {"prompt": "x"}
    assert source["clips"][0]["body"]["parameters"]["ratio"] == "9:16"
    assert source["clips"][0]["body"]["parameters"]["watermark"] is False


def test_the_catalog_says_which_clip_models_take_a_picture(env, source):
    add_model(env, "clip-i2v", upstream="happyhorse-1.1-i2v", provider="external", price_in=0, price_out=CLIP)
    add_model(env, "clip-r2v", upstream="happyhorse-1.1-r2v", provider="external", price_in=0, price_out=CLIP)
    caps = {m["id"]: m["capabilities"] for m in env.client.get("/portal/models").json()["items"]}
    assert caps["clip-x"]["video_image_input"] is False and "video_image_required" not in caps["clip-x"]
    assert caps["clip-i2v"]["video_image_required"] and caps["clip-i2v"]["video_image_kind"] == "first_frame"
    assert caps["clip-r2v"]["video_image_input"] and caps["clip-r2v"]["video_image_kind"] == "reference"
    for cap in (caps["clip-i2v"], caps["clip-r2v"]):
        assert "happyhorse" not in str(cap)
