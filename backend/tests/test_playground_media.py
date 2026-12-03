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
    @cl.post("/v1/images/edits")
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


def test_background_image_survives_retry_and_uses_one_charge(env):
    import uuid

    _cluster(env)
    uid = _login(env)
    operation = str(uuid.uuid4())
    payload = {"model": "img-1", "prompt": "queued picture", "operation_id": operation}
    path = "/portal/playground/images/jobs"
    first = env.client.post(path, headers=CSRF, json=payload)
    again = env.client.post(path, headers=CSRF, json=payload)
    assert first.status_code == again.status_code == 202
    job_id = first.json()["id"]
    assert again.json()["id"] == job_id
    assert env.client.post(path, headers=CSRF, json={**payload, "prompt": "different"}).status_code == 409
    for _ in range(100):
        result = env.client.get(f"{path}/{job_id}").json()
        if result["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert result["status"] == "completed" and result["cost"] > 0, result
    assert env.client.get(result["media"]["src"]).content == PNG
    assert env.db.scalar("SELECT COUNT(*) FROM usage_logs WHERE user_id=?", (uid,)) == 1
    assert env.db.scalar("SELECT payload IS NULL FROM playground_image_jobs WHERE id=?", (job_id,))
    assert env.client.get(path).json()["items"][0]["operation_id"] == operation
    env.client.post("/portal/auth/logout", headers=CSRF)
    _login(env, email="different+" + env.db.scalar("SELECT email FROM users"))
    assert env.client.get(f"{path}/{job_id}").status_code == 404


def test_background_image_recovers_saved_result_without_running_again(env):
    import uuid

    from app import image_jobs
    from .conftest import add_key

    uid = add_user(env)
    _, key_id = add_key(env, uid)
    job = image_jobs.enqueue(env.db, uid, key_id, {"model": "fixture", "prompt": "recovery"}, str(uuid.uuid4()), "-")
    assert image_jobs.claim(env.db, "worker-no-longer-running", 1)["id"] == job
    body = b'{"data":[{"b64_json":"' + base64.b64encode(PNG) + b'"}]}'
    media_id = "img_" + job[4:]
    playground_media.record_image(env.db, uid, model="fixture", prompt="recovery", size=None, edited=False,
                                  response_body=body, media_id=media_id)
    image_jobs.recover(env.db)
    assert image_jobs.get(env.db, uid, job)["status"] == "completed"
    assert image_jobs.get(env.db, uid, job)["media"]["id"] == media_id
    assert image_jobs.claim(env.db, "fresh-worker", 1) is None


def test_background_image_edit_uses_the_edit_endpoint(env):
    _cluster(env)
    uid = _login(env)
    path = "/portal/playground/images/jobs"
    source = "data:image/png;base64," + base64.b64encode(PNG + b"x" * (2 * 1024 * 1024)).decode()
    reply = env.client.post(path, headers=CSRF, json={"model": "img-1", "prompt": "edit picture", "image": source})
    assert reply.status_code == 202
    for _ in range(100):
        job = env.client.get(f"{path}/{reply.json()['id']}").json()
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert job["status"] == "completed" and job["edited"] == 1
    assert env.db.scalar("SELECT endpoint FROM usage_logs WHERE user_id=?", (uid,)) == "images/edits"


def test_a_queued_picture_that_cannot_be_saved_is_refunded(env, monkeypatch):
    # A background job has no open page to hand the bytes to: drawn and paid for but not saved
    # means the picture is lost, so the charge must come back.
    import uuid
    from app import playground_media

    _cluster(env)
    uid = _login(env)
    before = env.db.scalar("SELECT balance FROM wallets WHERE user_id=?", (uid,))
    monkeypatch.setattr(playground_media, "record_image", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    path = "/portal/playground/images/jobs"
    job_id = env.client.post(path, headers=CSRF, json={"model": "img-1", "prompt": "lost picture",
                                                          "operation_id": str(uuid.uuid4())}).json()["id"]
    for _ in range(100):
        result = env.client.get(f"{path}/{job_id}").json()
        if result["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert result["status"] == "failed", result
    assert env.db.scalar("SELECT balance FROM wallets WHERE user_id=?", (uid,)) == before
    assert env.db.scalar("SELECT COUNT(*) FROM ledger WHERE user_id=? AND kind='refund'", (uid,)) == 1
