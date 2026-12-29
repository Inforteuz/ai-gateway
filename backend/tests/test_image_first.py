"""New pictures from the owner's subscription behind OR: first until a set day, a backup after it (2026-12-29)."""
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import image_free

from .conftest import add_model, bearer
from .test_image_pro_backup import _env, _picture, _size

ROW, UP = "omni-rasm-2", "x/picture"


@pytest.fixture
def pics(env, monkeypatch):
    """Image Pro on the cluster, OR's two rows and the free model; each answers or fails as told."""
    calls, key = _env(env)
    st = {"order": [], "bodies": {}, "fail": {}, "pic": _picture(2848, 1600, "JPEG")}
    cluster, ext = FastAPI(), FastAPI()

    def answer(name, body):
        st["order"].append(name)
        st["bodies"][name] = body
        if name in st["fail"]:
            return JSONResponse({"error": {"message": "no", "code": "upstream_failed"}}, status_code=st["fail"][name])
        return {"created": 1, "data": [{"b64_json": st["pic"] if name == "own" else _picture(2048, 2048, "JPEG")}]}

    @cluster.get("/cluster/status")
    async def status():
        return {"workers": [{"model": "image-pro", "available": True}]}

    @cluster.post("/v1/images/{kind}")
    async def by_cluster(kind: str, request: Request):
        return answer("cluster", await request.json())

    @ext.post("/v1/images/{kind}")
    async def by_omni(kind: str, request: Request):
        body = await request.json()
        return answer("own" if body["model"] == UP else "gemini", body)

    async def free(client, settings, upstream, prompt, *a, **kw):
        st["order"].append("free")
        if "free" in st["fail"]:
            from app.common import ApiError
            raise ApiError(502, "upstream_error", "yo'q", "server_error", en="no")
        return {"created": 1, "data": [{"b64_json": _picture(1024, 1024, "JPEG")}]}
    monkeypatch.setattr(image_free, "generate", free)
    monkeypatch.setattr(image_free, "ready", lambda s: True)
    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cluster), base_url="http://cluster")
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://front-tunnel")
    env.app.state.route_backoff = {}
    env.db.set_setting("omni_image_backup", ROW)
    env.db.set_setting("omni_media_first_until", "2099-01-01")
    add_model(env, ROW, upstream=UP, provider="omni", listed=0, price_in=1, price_out=1)
    add_model(env, "sable-image", upstream="flux-2-klein-4b", provider="external")
    st["key"] = key
    return st


def _draw(env, st, model="sable-image-pro", edit=False, **extra):
    body = {"model": model, "prompt": "kulib turgan echki", "size": "1536x1024", **extra}
    if edit:
        body["image"] = "data:image/png;base64," + _picture(512, 384)
    return env.client.post("/v1/images/edits" if edit else "/v1/images/generations", headers=bearer(st["key"]), json=body)


def test_it_draws_first_and_is_asked_only_for_what_it_knows(env, pics):
    r = _draw(env, pics, quality="high", style="vivid", user="u")
    assert r.status_code == 200, r.text
    assert pics["order"] == ["own"] and _size(r.json()["data"][0]["b64_json"]) == ("JPEG", (2848, 1600))
    body = pics["bodies"]["own"]
    assert set(body) == {"model", "prompt", "n", "response_format", "resolution", "aspect_ratio"}
    assert (body["resolution"], body["aspect_ratio"], body["response_format"], body["n"]) == ("2k", "3:2", "b64_json", 1)
    assert UP not in r.text and ROW not in r.text and ROW not in str(r.headers)
    row = env.db.one("SELECT model, completion_tokens FROM usage_logs WHERE status_code=200")
    assert row["model"] == "sable-image-pro" and row["completion_tokens"] > 0


def test_the_plain_model_gets_a_plain_picture(env, pics):
    r = _draw(env, pics, model="sable-image", size="1024x1024")
    assert r.status_code == 200 and pics["order"] == ["own"]
    assert (pics["bodies"]["own"]["resolution"], pics["bodies"]["own"]["aspect_ratio"]) == ("1k", "1:1")
    assert env.db.scalar("SELECT model FROM usage_logs WHERE status_code=200") == "sable-image"


def test_the_rest_draw_when_it_fails_in_order(env, pics):
    pics["fail"] = {"own": 502, "cluster": 503, "gemini": 502}
    r = _draw(env, pics)
    assert r.status_code == 200, r.text
    assert pics["order"] == ["own", "cluster", "gemini", "free"]
    assert _size(r.json()["data"][0]["b64_json"])[1] == (2048, 2048)          # still Image Pro's size


def test_a_failed_row_rests_and_the_next_picture_does_not_wait_for_it(env, pics):
    pics["fail"] = {"own": 502}
    assert _draw(env, pics).status_code == 200 and pics["order"] == ["own", "cluster"]
    assert _draw(env, pics).status_code == 200 and pics["order"][2:] == ["cluster"]


def test_after_the_day_it_is_the_second_backup(env, pics):
    env.db.set_setting("omni_media_first_until", "2020-01-01")
    pics["fail"] = {"cluster": 503, "gemini": 502}
    assert _draw(env, pics).status_code == 200 and pics["order"] == ["cluster", "gemini", "own"]
    pics["order"].clear()
    pics["fail"] = {"cluster": 503, "gemini": 502, "own": 502}
    assert _draw(env, pics).status_code == 200 and pics["order"] == ["cluster", "gemini", "own", "free"]


def test_the_plain_models_backups(env, pics):
    env.db.set_setting("omni_media_first_until", "")
    pics["fail"] = {"free": 502, "gemini": 502, "own": 502}
    r = _draw(env, pics, model="sable-image", size="1024x1024")
    assert r.status_code == 200, r.text
    assert pics["order"] == ["free", "gemini", "own", "cluster"]


def test_edits_never_go_there(env, pics):
    pics["fail"] = {"cluster": 503, "gemini": 502}
    assert _draw(env, pics, edit=True).status_code >= 500 and "own" not in pics["order"]


def test_a_refused_description_is_final(env, pics):
    pics["fail"] = {"own": 400}
    assert _draw(env, pics).status_code == 400 and pics["order"] == ["own"]
