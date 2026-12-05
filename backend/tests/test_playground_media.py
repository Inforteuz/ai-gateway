"""Playground history (2026-12-03): pictures and clips made in the console follow the account;
the display currency is an account setting picked at sign-up."""
import base64
import time
import uuid
from threading import Event

import httpx
from fastapi import FastAPI, Request

from app import billing, image_jobs, playground_media
from app.db import now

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
                        json={"email": "c@test.uz", "password": "parol-12345", "currency": "usd", "accept_terms": True})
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
    assert result["status"] == "failed" and result["cost"] == 0, result
    assert env.db.scalar("SELECT balance FROM wallets WHERE user_id=?", (uid,)) == before
    assert env.db.scalar("SELECT COUNT(*) FROM ledger WHERE user_id=? AND kind='refund'", (uid,)) == 1


def test_recover_retries_failed_image_refund_and_restores_key_limit(env, monkeypatch):
    _cluster(env)
    uid = _login(env)
    balance = "SELECT balance FROM wallets WHERE user_id=?"
    before = env.db.scalar(balance, (uid,))
    failed = Event()
    credit = billing.credit_tx

    def fail_once(c, **fields):
        result = credit(c, **fields)
        if fields["kind"] == "refund" and not failed.is_set():
            failed.set()
            raise RuntimeError("refund transaction interrupted")
        return result

    monkeypatch.setattr(billing, "credit_tx", fail_once)
    monkeypatch.setattr(playground_media, "record_image", lambda *args, **kwargs: None)
    path = "/portal/playground/images/jobs"
    response = env.client.post(path, headers=CSRF, json={
        "model": "img-1", "prompt": "recover the image charge", "operation_id": str(uuid.uuid4()),
    })
    assert response.status_code == 202
    job_id = response.json()["id"]
    assert failed.wait(timeout=5)
    owner = env.app.state.instance_id
    # The live task owns the job while it finalizes. Once it exits, the same
    # application can recover the job even though its lease is still healthy.
    image_jobs.recover(env.db, owner, (job_id,))
    assert image_jobs.get(env.db, uid, job_id)["status"] == "running"
    charge = env.db.one("SELECT id,key_id,cost FROM usage_logs WHERE request_id=?", (job_id,))
    limit = 2 * charge["cost"]
    assert charge["cost"] > 0
    assert env.db.scalar(balance, (uid,)) == before - charge["cost"]
    assert billing._key_headroom(env.db.conn(), charge["key_id"], limit, now()) == charge["cost"]

    image_jobs.recover(env.db, owner)
    image_jobs.recover(env.db, owner)
    image_jobs.finish(env.db, job_id, 503, {"code": "image_interrupted"})
    job = env.client.get(f"{path}/{job_id}").json()
    assert job["status"] == "failed" and job["cost"] == 0
    assert env.client.get(path).json()["items"][0]["cost"] == 0
    assert env.db.scalar(balance, (uid,)) == before
    assert billing._key_headroom(env.db.conn(), charge["key_id"], limit, now()) == limit
    assert env.db.scalar("SELECT cost FROM usage_logs WHERE id=?", (charge["id"],)) == 0
    refunds = env.db.all("SELECT amount,usage_id FROM ledger WHERE user_id=? AND kind='refund'", (uid,))
    assert [(refund["amount"], refund["usage_id"]) for refund in refunds] == [(charge["cost"], charge["id"])]


def test_recovered_image_job_cannot_be_charged_or_saved_by_a_late_worker(env):
    uid = add_user(env, balance_som=100)
    _, key_id = add_key(env, uid)
    balance = "SELECT balance FROM wallets WHERE user_id=?"
    before = env.db.scalar(balance, (uid,))
    job = image_jobs.enqueue(env.db, uid, key_id, {"model": "fixture", "prompt": "late result"}, str(uuid.uuid4()), "-")
    assert image_jobs.claim(env.db, "worker-no-longer-running", 1)["id"] == job
    image_jobs.recover(env.db)
    assert image_jobs.get(env.db, uid, job)["status"] == "failed"

    charge = billing.settle(env.db, request_id=job, user_id=uid, key_id=key_id, model="fixture",
                            endpoint="images/generations", reserved=before, free=False, price_in=before,
                            price_out=before, prompt_tokens=100, completion_tokens=100, status_code=200,
                            stream=False, image_job_id=job)
    assert charge.cost == 0 and env.db.scalar(balance, (uid,)) == before
    body = b'{"data":[{"b64_json":"' + base64.b64encode(PNG) + b'"}]}'
    assert playground_media.record_image(env.db, uid, model="fixture", prompt="late result", size=None,
                                         edited=False, response_body=body, job_id=job) is None


def test_activity_names_what_just_finished_for_the_console_alerts(env):
    """2026-12-05: a clip or picture finished while the user was on another page told them nothing."""
    _cluster(env)
    _login(env)
    start = now() - 1
    vid = env.client.post("/portal/playground/videos", headers=CSRF,
                          json={"model": "vid-1", "prompt": "a kitten", "size": "1280x720"}).json()["id"]
    job = env.client.post("/portal/playground/images/jobs", headers=CSRF,
                          json={"model": "img-1", "prompt": "a house", "operation_id": str(uuid.uuid4())}).json()["id"]
    for _ in range(100):
        items = {i["id"]: i for i in env.client.get(f"/portal/playground/activity?since={start}").json()["items"]}
        if items.get(vid, {}).get("status") == "completed" and items.get(job, {}).get("status") == "completed":
            break
        time.sleep(0.05)
    clip, picture = items[vid], items[job]
    assert clip["kind"] == "video" and clip["prompt"] == "a kitten" and clip["finished_at"] and clip["eta_seconds"] is None
    assert picture["kind"] == "image" and picture["media_id"] == "img_" + job[4:] and picture["finished_at"]
    # an hour back at most, and nothing finished before `since`
    later = env.client.get(f"/portal/playground/activity?since={now() + 5}").json()["items"]
    assert later == []
    # another account sees none of it
    env.client.post("/portal/auth/logout", headers=CSRF)
    _login(env, email="other@test.uz")
    assert env.client.get(f"/portal/playground/activity?since={start}").json()["items"] == []


def test_eta_is_the_median_of_recent_clips(env):
    playground_media._eta_cache.clear()
    assert playground_media.eta_seconds(env.db, "nothing-yet") == playground_media.ETA_DEFAULT["video"]
    uid = add_user(env, "e@test.uz")
    key, key_id = add_key(env, uid)
    with env.db.tx() as c:
        for n, span in enumerate((80, 100, 300)):
            c.execute("""INSERT INTO video_jobs(id, user_id, key_id, model, public_model, upstream, prompt, prompt_chars,
                             status, progress, seconds, size, free, price, hold, cost, ip, created_at, started_at, completed_at)
                         VALUES (?,?,?,?,?,?,?,?,'completed',100,5,'1280x720',0,0,0,0,'',?,?,?)""",
                      (f"video_{n:024x}", uid, key_id, "m", "m", "u", "p", 1, 1000, 1000, 1000 + span))
    playground_media._eta_cache.clear()
    assert playground_media.eta_seconds(env.db, "m") == 100
