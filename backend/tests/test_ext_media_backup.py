"""Pictures and clips fall over to a second account of the same source (2026-12-07).

The first account refusing for its own reasons (quota 429, auth 401/403, server 5xx) hands the
picture or the clip to `external_backup_*`; a content or face refusal is the client's answer and
is not repeated. A clip started on the second account is polled there too.
"""
import asyncio

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import ext_media
from app.common import ApiError

PNG = b"\x89PNG\r\n\x1a\n" + b"\x07" * 64
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x02" * 64
PRIMARY, BACKUP = "Bearer plan-key", "Bearer backup-key"


@pytest.fixture
def two(env, monkeypatch):
    state = {"calls": [], "primary": "429", "backup": "ok"}
    app = FastAPI()

    def refuse(auth):
        mode = state["primary"] if auth == PRIMARY else state["backup"]
        if mode == "429":
            return JSONResponse({"code": "Throttling.AllocationQuota", "message": "quota"}, status_code=429)
        if mode == "403":
            return JSONResponse({"code": "AccessDenied.Unpurchased", "message": "no plan"}, status_code=403)
        if mode == "face":
            return JSONResponse({"code": "FaceDetectionSuspect", "message": "face"}, status_code=400)
        if mode == "silent":
            raise httpx.ReadTimeout("no answer")
        if mode == "unreachable":
            raise httpx.ConnectError("refused")
        return None

    @app.post(ext_media.IMAGE_PATH)
    async def picture(request: Request):
        auth = request.headers.get("authorization")
        state["calls"].append(("picture", auth))
        return refuse(auth) or {"output": {"choices": [{"message": {"content": [{"image": "https://files.example/p.png"}]}}]}}

    @app.post(ext_media.VIDEO_PATH)
    async def clip(request: Request):
        auth = request.headers.get("authorization")
        state["calls"].append(("clip", auth))
        return refuse(auth) or {"output": {"task_id": "task-1", "task_status": "PENDING"}}

    @app.get(ext_media.TASK_PATH + "{task_id}")
    async def poll(task_id: str, request: Request):
        state["calls"].append(("poll", request.headers.get("authorization")))
        return {"output": {"task_status": "SUCCEEDED", "video_url": "https://files.example/c.mp4"}}

    files = {"/p.png": (PNG, "image/png"), "/c.mp4": (MP4, "video/mp4")}
    monkeypatch.setattr(ext_media, "_fetch_public", lambda url, limit, timeout: files[httpx.URL(url).path])
    monkeypatch.setattr(ext_media, "POLL_EVERY", 0.01)
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://external")
    env.db.set_setting("external_base_url", "https://plan.example/compatible-mode/v1")
    env.db.set_setting("external_api_key", "plan-key")
    env.db.set_setting("external_backup_base_url", "https://backup.example/compatible-mode/v1")
    env.db.set_setting("external_backup_api_key", "backup-key")
    return state


def _picture(env):
    return asyncio.run(ext_media.generate_image(env.app.state.ext_http, env.db.get_settings(),
                                                "wan2.7-image-pro", "an apple", "1024*1024", 1))


def _clip(env):
    return asyncio.run(ext_media.render_video(env.app.state.ext_http, env.db.get_settings(),
                                              "wan3.0-video", "a boat", "1280x720"))


@pytest.mark.parametrize("refusal", ["429", "403"])
def test_a_picture_the_first_account_cannot_draw_is_drawn_by_the_second(env, two, refusal):
    two["primary"] = refusal
    out = _picture(env)
    assert len(out["data"]) == 1
    assert two["calls"] == [("picture", PRIMARY), ("picture", BACKUP)]


def test_a_face_refusal_is_the_answer_and_is_not_repeated(env, two):
    two["primary"] = "face"
    with pytest.raises(ApiError) as err:
        _picture(env)
    assert err.value.code == "face_rejected"
    assert two["calls"] == [("picture", PRIMARY)]


def test_without_a_second_account_the_first_refusal_stands(env, two):
    env.db.set_setting("external_backup_api_key", "")
    with pytest.raises(ApiError) as err:
        _picture(env)
    assert err.value.status == 503 and two["calls"] == [("picture", PRIMARY)]


def test_a_working_first_account_never_touches_the_second(env, two):
    two["primary"] = "ok"
    _picture(env)
    _clip(env)
    assert all(auth == PRIMARY for _, auth in two["calls"])


def test_a_clip_started_on_the_second_account_is_polled_there(env, two):
    assert _clip(env) == MP4
    assert two["calls"][:2] == [("clip", PRIMARY), ("clip", BACKUP)]
    assert {auth for kind, auth in two["calls"] if kind == "poll"} == {BACKUP}


def test_both_accounts_refusing_ends_with_the_second_refusal(env, two):
    two["backup"] = "429"
    with pytest.raises(ApiError) as err:
        _clip(env)
    assert err.value.code == "model_unavailable"         # a used-up plan is not "busy": retrying cannot help
    assert two["calls"] == [("clip", PRIMARY), ("clip", BACKUP)]


def test_the_admin_settings_keep_the_backup_key_secret(env):
    from .test_instances_admin import as_admin
    as_admin(env)
    csrf = {"X-SF-CSRF": "1"}
    r = env.client.put("/portal/admin/settings", headers=csrf, json={
        "external_backup_base_url": "https://backup.example/compatible-mode/v1", "external_backup_api_key": "backup-key"})
    assert r.status_code == 200, r.text
    got = env.client.get("/portal/admin/settings").json()
    assert got["external_backup_base_url"] == "https://backup.example/compatible-mode/v1"
    assert got["external_backup_api_key_set"] is True and "backup-key" not in str(got)
    env.client.put("/portal/admin/settings", headers=csrf, json={"external_backup_api_key": ""})
    assert env.db.get_settings()["external_backup_api_key"] == "backup-key"          # an empty field keeps it
    env.client.put("/portal/admin/settings", headers=csrf, json={"clear_external_backup_api_key": True})
    assert env.db.get_settings()["external_backup_api_key"] == ""


def test_a_clip_start_left_unanswered_is_not_started_again_on_the_second_account(env, two):
    # 2026-12-10: an image-to-video clip waited 60 s on each account (122 s) and got no video. The
    # first account may have made the task anyway: starting it again could charge for two clips.
    two["primary"] = "silent"
    with pytest.raises(ApiError) as err:
        _clip(env)
    assert (err.value.status, err.value.code) == (504, "upstream_timeout")
    assert two["calls"] == [("clip", PRIMARY)]


def test_a_clip_whose_first_account_cannot_be_reached_goes_to_the_second(env, two):
    two["primary"] = "unreachable"
    assert _clip(env) == MP4
    assert two["calls"][:2] == [("clip", PRIMARY), ("clip", BACKUP)]
