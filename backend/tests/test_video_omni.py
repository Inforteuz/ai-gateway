"""Clips from the owner's subscription behind OR (app/video_omni.py): first until a set day, a backup after it."""
from __future__ import annotations

import base64
import time

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import capacity, ext_media, video_omni, videos

from .conftest import add_key, add_model, add_user, bearer
from .test_videos import run_one

MAIN = b"\0\0\0\x20ftypisom" + b"main"
OWN = b"\0\0\0\x20ftypisom" + b"own"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x07" * 64
BUSY = (503, "server_busy", "Video capacity for today is used up.")
NO_ID = "xAI video generation did not return request_id"


@pytest.fixture
def src(env, monkeypatch):
    st = {"order": [], "bodies": [], "cluster": None, "omni": 200, "said": NO_ID, "url": "https://vidgen.x.ai/b/c.mp4",
          "reserve": [], "raise": None}
    cluster, omni = FastAPI(), FastAPI()

    @cluster.post("/v1/videos/generations")
    async def generate(request: Request):
        st["order"].append("cluster")
        st["reserve"].append((await request.json()).get("reserve", False))
        if st["cluster"] is None:
            return {"data": [{"b64_mp4": base64.b64encode(MAIN).decode(), "mime_type": "video/mp4", "seconds": 8, "size": "1280x720"}]}
        status, code, message = st["cluster"]
        return JSONResponse({"error": {"message": message, "code": code}}, status_code=status)

    @omni.post("/v1/videos/generations")
    async def draw(request: Request):
        st["order"].append("omni")
        st["bodies"].append(await request.json())
        assert request.headers["authorization"] == "Bearer omni-key"
        if st["raise"]:
            raise st["raise"]
        if st["omni"] != 200:
            return JSONResponse({"error": {"message": st["said"], "code": "upstream_error"}}, status_code=st["omni"])
        return {"created": 1, "data": [{"url": st["url"], "format": "mp4"}]}

    async def enhance(state, settings, prompt):
        return "richer: " + prompt

    async def download(url, *, limit=0):
        st["order"].append("file")
        return OWN
    monkeypatch.setattr(videos, "enhance_prompt", enhance)
    monkeypatch.setattr(ext_media, "_download", download)
    monkeypatch.setattr(video_omni, "_rest_until", 0.0)
    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cluster), base_url="http://cluster")
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=omni))
    for k, v in {"cluster_base_url": "http://cluster/v1", "omni_base_url": "http://omni/v1", "omni_api_key": "omni-key",
                 "omni_video_model": "x/clip", "omni_media_first_until": "2099-01-01", "video_reserve_key": "",
                 "video_max_concurrent": "0", "free_mode": "1"}.items():
        env.db.set_setting(k, v)
    env.clip_key = add_key(env, add_user(env, balance_som=12_000))[0]
    add_model(env, "clip-1", upstream="flow", provider="cluster", price_in=0, price_out=5)
    return st


def _clip(env, key=None, **body):
    r = env.client.post("/v1/videos", headers=bearer(key or env.clip_key), json={"model": "clip-1", "prompt": "a boat", **body})
    assert r.status_code == 200, r.text
    return run_one(env)


def _saved(env, job):
    r = env.client.get(f"/v1/videos/{job['id']}/content", headers=bearer(env.clip_key))
    return r.content


def test_it_draws_first_until_the_day_named(env, src):
    job = _clip(env, size="720x1280", input_reference="data:image/png;base64," + base64.b64encode(PNG).decode())
    assert job["status"] == "completed" and src["order"] == ["omni", "file"]
    assert (job["size"], job["seconds"]) == ("720x1280", "8") and _saved(env, job) == OWN
    body = src["bodies"][0]
    assert (body["model"], body["prompt"], body["aspect_ratio"], body["duration"], body["resolution"]) == \
        ("x/clip", "richer: a boat", "9:16", 8, "720p")
    assert body["image_url"].startswith("data:image/png;base64,") and body["timeout_ms"] == video_omni.FIRST_TIMEOUT * 1000


def test_after_that_day_it_is_only_a_backup(env, src):
    env.db.set_setting("omni_media_first_until", "2020-01-01")
    assert _clip(env)["status"] == "completed" and src["order"] == ["cluster"]
    src["cluster"] = BUSY
    assert _clip(env)["status"] == "completed" and src["order"][1:] == ["cluster", "omni", "file"]
    src["cluster"] = (400, "content_refused", "The description is about somebody else's character.")
    src["order"].clear()
    assert _clip(env)["status"] == "failed" and src["order"] == ["cluster"]


@pytest.mark.parametrize("status, rest", [(403, video_omni.REFUSED_REST), (429, video_omni.REFUSED_REST),
                                          (502, video_omni.FAILED_REST), (504, video_omni.FAILED_REST), (400, 0)])
def test_when_it_fails_the_usual_source_draws_and_it_rests(env, src, status, rest):
    src["omni"] = status
    job = _clip(env)
    assert job["status"] == "completed" and src["order"] == ["omni", "cluster"] and _saved(env, job) == MAIN
    assert max(0, video_omni._rest_until - time.time()) == pytest.approx(rest, abs=20)
    _clip(env)
    assert src["order"][2:] == (["cluster"] if rest else ["omni", "cluster"])


def test_asked_first_it_is_not_asked_again_as_a_backup(env, src):
    src["omni"], src["cluster"] = 400, BUSY
    assert _clip(env)["status"] == "failed" and src["order"] == ["omni", "cluster"]


@pytest.mark.parametrize("until", ["2099-01-01", ""])
def test_a_refused_description_goes_nowhere_else(env, src, until):
    env.db.set_setting("omni_media_first_until", until)
    src["omni"], src["said"], src["cluster"] = 400, "Rejected by content moderation", BUSY
    job = _clip(env)
    assert job["status"] == "failed" and job["cost"] == 0 and src["order"] == (["omni"] if until else ["cluster", "omni"])


def test_no_answer_in_time(env, src):
    src["raise"] = httpx.ReadTimeout("slow")
    assert _clip(env)["status"] == "completed" and src["order"] == ["omni", "cluster"]
    env.db.set_setting("omni_media_first_until", "")
    video_omni._rest_until, src["cluster"] = 0.0, BUSY
    assert _clip(env)["status"] == "failed" and src["order"][2:] == ["cluster", "omni"]


@pytest.mark.parametrize("url", ["https://example.com/c.mp4", "https://evilx.ai/c.mp4", "", None])
def test_only_the_sources_own_address_is_fetched(env, src, url):
    src["url"] = url
    job = _clip(env)
    assert job["status"] == "completed" and "file" not in src["order"] and _saved(env, job) == MAIN


def test_the_owners_reserve_accounts_come_after_it(env, src):
    env.db.set_setting("omni_media_first_until", "")
    admin = add_key(env, add_user(env, "owner@x.uz", balance_som=12_000, role="admin"))[0]
    src["cluster"], src["omni"] = BUSY, 502
    _clip(env, key=admin)
    assert src["order"] == ["cluster", "omni", "cluster"] and src["reserve"] == [False, True]
    src["order"].clear(), src["reserve"].clear()          # it rests: the reserve is asked for at once
    _clip(env, key=admin)
    assert src["order"] == ["cluster"] and src["reserve"] == [True]


def test_off_without_its_model(env, src):
    env.db.set_setting("omni_video_model", "")
    assert _clip(env)["status"] == "completed" and src["order"] == ["cluster"]


def test_the_day_is_counted_in_tashkent(monkeypatch):
    s = {"omni_media_first_until": "2027-01-04"}
    monkeypatch.setattr(capacity.time, "time", lambda: 1799002799.0)      # 2027-01-03 23:59:59 in Tashkent
    assert capacity.media_first(s)
    monkeypatch.setattr(capacity.time, "time", lambda: 1799002800.0)      # 2027-01-04 00:00
    assert not capacity.media_first(s)
    assert not capacity.media_first({"omni_media_first_until": "soon"}) and not capacity.media_first({})
