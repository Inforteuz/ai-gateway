"""The last reserve for clips (app/video_reserve.py): asked only after the cluster could not draw, only with a key."""
from __future__ import annotations

import base64
import json
import time

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app import video_reserve, videos
from cluster import server as cluster_server

from .conftest import add_key, add_model, add_user, bearer
from .test_videos import run_one

MP4 = b"\0\0\0\x20ftypisom" + b"\0" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x07" * 64
QUOTA = "You have exceeded your ZeroGPU quota (112s requested vs. 88s left). Try again in 23:56:18."


@pytest.fixture
def two(env, monkeypatch):
    """A cluster that refuses as told, and the reserve's server."""
    st = {"cluster": (503, "server_busy", "Video capacity for today is used up."), "asked": 0, "joined": [], "files": 0,
          "auth": set(), "answer": None}
    cluster, demo = FastAPI(), FastAPI()

    @cluster.post("/v1/videos/generations")
    async def generate():
        st["asked"] += 1
        if st["cluster"] is None:
            return {"data": [{"b64_mp4": base64.b64encode(MP4 + b"main").decode(), "mime_type": "video/mp4", "seconds": 8, "size": "1280x720"}]}
        status, code, message = st["cluster"]
        return JSONResponse({"error": {"message": message, "code": code}}, status_code=status)

    @demo.get("/config")
    async def config(request: Request):
        st["auth"].add(request.headers.get("x-hf-authorization"))
        return {"dependencies": [{"id": 0, "api_name": "on_image_upload"}, {"id": 2, "api_name": "generate_video"}]}

    @demo.post("/gradio_api/upload")
    async def upload(request: Request):
        assert PNG in await request.body()
        st["files"] += 1
        return ["/tmp/gradio/frame.png"]

    @demo.post("/gradio_api/queue/join")
    async def join(request: Request):
        st["joined"].append(await request.json())
        return {"event_id": "e"}

    @demo.get("/gradio_api/queue/data")
    async def data():
        done = st["answer"] or {"success": True, "output": {"data": [{"url": f"{video_reserve.HOST}/gradio_api/file=/tmp/c.mp4"}, 7]}}

        async def events():
            for m in ({"msg": "estimation"}, {"msg": "progress"}, {"msg": "process_completed", **done}):
                yield f"data: {json.dumps(m)}\n\n"
        return StreamingResponse(events(), media_type="text/event-stream")

    @demo.get("/gradio_api/{path:path}")
    async def clip(path: str):
        return StreamingResponse(iter([MP4]), media_type="video/mp4")

    async def enhance(state, settings, prompt):
        return "richer: " + prompt
    monkeypatch.setattr(videos, "enhance_prompt", enhance)
    monkeypatch.setattr(video_reserve, "_rest", ("", 0.0))
    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cluster), base_url="http://cluster")
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=demo))
    env.db.set_setting("cluster_base_url", "http://cluster/v1")
    env.db.set_setting("video_reserve_key", "hf_reservekey1")
    env.db.set_setting("video_max_concurrent", "0")
    env.db.set_setting("free_mode", "1")
    env.reserve_key = add_key(env, add_user(env, balance_som=12_000))[0]
    add_model(env, "clip-1", upstream="flow", provider="cluster", price_in=0, price_out=5)
    return st


def _clip(env, **body):
    r = env.client.post("/v1/videos", headers=bearer(env.reserve_key), json={"model": "clip-1", "prompt": "a boat", **body})
    assert r.status_code == 200, r.text
    return run_one(env)


def test_a_clip_the_cluster_cannot_draw_comes_from_the_reserve(env, two):
    job = _clip(env, size="720x1280", input_reference="data:image/png;base64," + base64.b64encode(PNG).decode())
    assert job["status"] == "completed" and (job["size"], job["seconds"]) == ("704x1280", "8")
    sent = two["joined"][0]
    assert sent["fn_index"] == 2 and two["files"] == 1 and two["auth"] == {"Bearer hf_reservekey1"}
    frame, prompt, seconds, _, _, _, height, width = sent["data"]
    assert frame["path"] == "/tmp/gradio/frame.png" and prompt == "richer: a boat" and (seconds, width, height) == (8, 704, 1280)


def test_a_working_cluster_never_touches_the_reserve(env, two):
    two["cluster"] = None
    assert _clip(env)["status"] == "completed" and not two["joined"]


@pytest.mark.parametrize("refusal, asked", [
    ((503, "model_unavailable", "Video generation is unavailable right now."), 1),
    ((504, "timeout", "The video took too long to render. Try again."), 1),
    ((502, "generation_failed", "The video could not be started. Try again."), 1),
    ((502, "generation_failed", "The video could not be generated. Try a different description."), 0),
    ((502, "invalid_image", "The image could not be used as the first frame."), 0),
    ((400, "invalid_image", "`image` is not valid base64."), 0)])
def test_only_failures_of_the_accounts_go_there(env, two, refusal, asked):
    two["cluster"] = refusal
    job = _clip(env)
    assert len(two["joined"]) == asked and job["status"] == ("completed" if asked else "failed")


def test_a_refused_description_is_explained_and_not_tried_elsewhere(env, two):
    said = cluster_server._VIDEO_ERRORS["others_content"][2]
    two["cluster"] = (400, "content_refused", said)
    job = _clip(env)
    assert job["status"] == "failed" and not two["joined"] and job["cost"] == 0
    error = json.loads(job["error"]) if isinstance(job["error"], str) else job["error"]
    assert error["code"] == "content_refused" and "original characters" in error["message"]
    assert error["message"].endswith("You were not charged.")


def test_the_words_it_looks_for_are_the_clusters_own():
    for code in ("generation_not_started", "account_error"):
        assert cluster_server._VIDEO_ERRORS[code][2].startswith(videos.NOT_STARTED)
    assert not cluster_server._VIDEO_ERRORS["generation_failed"][2].startswith(videos.NOT_STARTED)


def test_without_a_key_it_is_off(env, two):
    env.db.set_setting("video_reserve_key", "")
    assert _clip(env)["status"] == "failed" and not two["joined"] and not two["auth"]


def test_a_used_up_day_rests_it_and_keeps_the_first_error(env, two):
    two["answer"] = {"success": False, "output": {"error": QUOTA}}
    job = _clip(env)
    assert job["status"] == "failed" and "quota" not in job["error"].lower() and job["cost"] == 0
    assert video_reserve._rest[1] - time.time() == pytest.approx(23 * 3600 + 56 * 60 + 18 + 60, abs=20)
    _clip(env)
    assert len(two["joined"]) == 1                       # not asked again today
    env.db.set_setting("video_reserve_key", "hf_anotherkey1")   # a new key is asked at once
    two["answer"] = None
    assert _clip(env)["status"] == "completed" and len(two["joined"]) == 2


@pytest.mark.parametrize("answer", [
    {"success": False, "output": {"error": None}}, {"success": True, "output": {"data": [None, 7]}},
    {"success": True, "output": {"data": [{"url": "https://elsewhere.example/c.mp4"}]}}])
def test_a_broken_source_only_rests(env, two, answer):
    two["answer"] = answer
    assert _clip(env)["status"] == "failed"
    assert 0 < video_reserve._rest[1] - time.time() <= video_reserve.FAILED_REST


def test_a_key_that_was_not_accepted_is_told_apart():
    assert "not accepted" in str(video_reserve.refusal({"error": QUOTA + " Authenticate with a Hugging Face token for more quota"}))
    assert "used up" in str(video_reserve.refusal({"error": QUOTA}))


def test_the_admin_settings_keep_the_key_secret(env):
    from .test_instances_admin import as_admin
    as_admin(env)
    put = lambda **b: env.client.put("/portal/admin/settings", headers={"X-SF-CSRF": "1"}, json=b)
    r = put(video_reserve_key=" hf_verysecret1 \n")
    assert r.status_code == 200 and r.json()["video_reserve_key_set"] is True and "hf_verysecret1" not in r.text
    put(video_reserve_key="")
    assert env.db.get_settings()["video_reserve_key"] == "hf_verysecret1"
    assert "hf_verysecret1" not in env.client.get("/portal/admin/settings").text
    put(clear_video_reserve_key=True)
    assert env.db.get_settings()["video_reserve_key"] == ""


def test_a_key_of_another_service_is_refused_and_never_sent(env, two):
    """2026-12-24: the picture source's key was entered here too; a failed clip would have sent it to this source."""
    from .test_instances_admin import as_admin
    as_admin(env)
    r = env.client.put("/portal/admin/settings", headers={"X-SF-CSRF": "1"}, json={"video_reserve_key": "cfut_other-service"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_video_key"
    env.db.set_setting("video_reserve_key", "cfut_other-service")          # one stored before this check
    assert env.client.get("/portal/admin/settings").json()["video_reserve_key_set"] is False
    assert _clip(env)["status"] == "failed" and not two["joined"] and not two["auth"]
