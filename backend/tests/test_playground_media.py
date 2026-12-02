"""Playground history (2026-12-03): pictures and clips made in the console follow the account;
the display currency is an account setting picked at sign-up."""
import base64
import time

import httpx
from fastapi import FastAPI, Request

from app import playground_media

from .conftest import CSRF, add_key, add_model, add_user, bearer

PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 24
CLIP = b"\x00\x00\x00\x18ftypisom" + b"\x02" * 32


def _login(env, email="m@test.uz", balance_som=20_000):
    uid = add_user(env, email, balance_som=balance_som)
    r = env.client.post("/portal/auth/login", json={"email": email, "password": "parol-12345"}, headers=CSRF)
    assert r.status_code == 200, r.text
    return uid


def _cluster(env):
    cl = FastAPI()

    @cl.post("/v1/images/generations")
    async def gen(request: Request):
        await request.json()
        return {"created": 1, "data": [{"b64_json": base64.b64encode(PNG).decode(), "mime_type": "image/png"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 1000}}

    @cl.post("/v1/videos/generations")
    async def video():
        return {"model": "flow", "data": [{"b64_mp4": base64.b64encode(CLIP).decode(), "mime_type": "video/mp4",
                                           "seconds": 8, "size": "1280x720"}]}

    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cl), base_url="http://cluster")
    env.db.set_setting("cluster_base_url", "http://cluster/v1")
    env.db.set_setting("fastpath_enabled", "0")
    add_model(env, "img-1", upstream="gemini", provider="cluster")
    add_model(env, "vid-1", upstream="flow", provider="cluster", price_in=0, price_out=5_000 * 1_000_000)


def test_a_playground_picture_is_kept_on_the_account(env):
    _cluster(env)
    _login(env)
    r = env.client.post("/portal/playground/images", headers=CSRF, json={"model": "img-1", "prompt": "a red fox"})
    assert r.status_code == 200, r.text
    media_id = r.headers["x-sf-media-id"]
    items = env.client.get("/portal/playground/media").json()["items"]
    assert [i["id"] for i in items] == [media_id]
    item = items[0]
    assert item["kind"] == "image" and item["status"] == "done" and item["prompt"] == "a red fox"
    assert item["cost"] > 0 and item["src"] == f"/portal/playground/media/{media_id}/content"
    pic = env.client.get(item["src"])
    assert pic.content == PNG and pic.headers["content-type"] == "image/png"
    assert "private" in pic.headers["cache-control"]


def test_history_is_private_and_deletable(env):
    _cluster(env)
    _login(env)
    media_id = env.client.post("/portal/playground/images", headers=CSRF,
                               json={"model": "img-1", "prompt": "x"}).headers["x-sf-media-id"]
    env.client.post("/portal/auth/logout", headers=CSRF)
    _login(env, "other@test.uz")
    assert env.client.get("/portal/playground/media").json()["items"] == []
    assert env.client.get(f"/portal/playground/media/{media_id}/content").status_code == 404
    assert env.client.delete(f"/portal/playground/media/{media_id}", headers=CSRF).status_code == 404
    env.client.post("/portal/auth/logout", headers=CSRF)
    env.client.post("/portal/auth/login", json={"email": "m@test.uz", "password": "parol-12345"}, headers=CSRF)
    assert env.client.delete(f"/portal/playground/media/{media_id}").status_code == 403          # CSRF
    assert env.client.delete(f"/portal/playground/media/{media_id}", headers=CSRF).json() == {"ok": True}
    assert env.client.get("/portal/playground/media").json()["items"] == []
    assert env.client.get("/portal/playground/media/../etc/content").status_code == 404


def test_api_pictures_are_not_recorded(env):
    _cluster(env)
    uid = _login(env)
    raw, _ = add_key(env, uid)
    r = env.client.post("/v1/images/generations", headers=bearer(raw), json={"model": "img-1", "prompt": "x"})
    assert r.status_code == 200, r.text
    assert "x-sf-media-id" not in r.headers
    assert env.db.one("SELECT COUNT(*) AS n FROM playground_media")["n"] == 0


def test_a_playground_clip_outlives_the_one_day_file(env):
    _cluster(env)
    _login(env)
    vid = env.client.post("/portal/playground/videos", headers=CSRF,
                          json={"model": "vid-1", "prompt": "a kitten", "size": "1280x720"}).json()["id"]
    for _ in range(100):
        if env.client.get(f"/portal/playground/videos/{vid}").json()["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    item = env.client.get("/portal/playground/media").json()["items"][0]
    assert item["id"] == vid and item["kind"] == "video" and item["status"] == "completed"
    assert item["prompt"] == "a kitten" and item["has_clip"] and item["cost"] == 5_000 * 1_000_000
    with env.db.tx() as c:
        c.execute("DELETE FROM video_files WHERE job_id=?", (vid,))
    assert env.client.get(f"/portal/playground/media/{vid}/content").content == CLIP


def test_only_the_newest_rows_are_kept(env, monkeypatch):
    monkeypatch.setattr(playground_media, "KEEP", 3)
    uid = add_user(env, "k@test.uz")
    body = b'{"data":[{"b64_json":"' + base64.b64encode(PNG) + b'"}]}'
    ids = [playground_media.record_image(env.db, uid, model="m", prompt=str(n), size=None, edited=False,
                                         response_body=body) for n in range(5)]
    left = [r["id"] for r in env.db.all("SELECT id FROM playground_media WHERE user_id=?", (uid,))]
    assert set(left) <= set(ids) and len(left) == 3
    assert playground_media.record_image(env.db, uid, model="m", prompt="x", size=None, edited=False,
                                         response_body=b'{"data":[]}') is None


def test_the_display_currency_is_picked_at_sign_up_and_kept(env):
    env.db.set_setting("registration_open", "1")
    r = env.client.post("/portal/auth/register", headers=CSRF,
                        json={"email": "c@test.uz", "password": "parol-12345", "currency": "usd"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["currency"] == "usd"
    assert env.client.get("/portal/auth/me").json()["user"]["currency"] == "usd"
    assert env.client.put("/portal/account/currency", headers=CSRF, json={"currency": "eur"}).status_code == 422
    assert env.client.put("/portal/account/currency", headers=CSRF, json={"currency": "uzs"}).json() == {"currency": "uzs"}
    assert env.client.get("/portal/auth/me").json()["user"]["currency"] == "uzs"
    env.client.post("/portal/auth/logout", headers=CSRF)
    assert env.client.put("/portal/account/currency", headers=CSRF, json={"currency": "usd"}).status_code == 401
    r = env.client.post("/portal/auth/login", json={"email": "c@test.uz", "password": "parol-12345"}, headers=CSRF)
    assert r.json()["user"]["currency"] == "uzs"
