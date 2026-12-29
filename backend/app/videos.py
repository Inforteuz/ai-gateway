"""/v1/videos: OpenAI-compatible async video generation on the cluster's video model.

A clip takes minutes, so POST /v1/videos only queues a job and answers at once. A background
worker (worker(), started in main's lifespan) runs the queue; the client polls
GET /v1/videos/{id} and then downloads GET /v1/videos/{id}/content. The shapes follow
OpenAI's Videos API, so `client.videos.create / retrieve / download_content` work unchanged.

Billing: one clip is billed as CLIP_TOKENS (1,000,000) output tokens, i.e. it costs exactly
the model's `price_out_per_1m`, whatever its length. The price is held when the job is
created; the hold lives on the job row (`video_jobs.hold`, counted in wallets.held) instead
of `reservations`, because a reservation is leased to one app process and expires, while a
queued clip may wait for minutes and must survive a restart. When the job ends it goes
through billing.settle like any other request: one usage row (endpoint "videos") and, if
anything was charged, one ledger entry. A failed job is logged with cost 0.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import time
import uuid

import anyio
import httpx
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from . import billing, branding, capacity, catalog, directions, ext_media, gateway, media_plan, model_gate, playground_media, prompt_boost, video_omni, video_reserve
from .common import ApiError, client_ip
from .db import Database, now

router = APIRouter(prefix="/v1", tags=["videos"])

log = logging.getLogger("videos")

# Cluster models (models.upstream_name) that render video. Only these take /v1/videos.
VIDEO_UPSTREAMS = frozenset({"flow", "flow-pro"})
# "flow-pro" (owner's call 2026-11-12): the prompt is first rewritten by a local model into a
# detailed text-to-video prompt, and the cluster raises the clip's frame rate (cluster/video_post.py).
PRO_UPSTREAM = "flow-pro"
ENHANCE_TIMEOUT = 30.0
ENHANCE_SYSTEM = prompt_boost.VIDEO_SYSTEM
# One clip is billed as this many output tokens, so its price is the model's price_out_per_1m.
CLIP_TOKENS = 1_000_000
NOT_STARTED = "The video could not be started"      # cluster/server.py _VIDEO_ERRORS: nothing was drawn yet
UPSTREAM_TIMEOUT = 420.0      # the cluster renders a clip in a few minutes; past this it is not coming
RESERVE_TIMEOUT = 600.0       # added for the owner's clips: the cluster may draw them again on the reserve account
FILE_TTL = 86400              # finished clips are kept for a day (expires_at), then purged
QUEUE_LIMIT = 3600            # a job still queued after an hour is failed and its hold released
RECOVER_EVERY = 30            # seconds between scans for jobs whose worker died
IDLE_WAIT = 2.0               # the worker looks at the queue at least this often
POLL_RPM = 120                # status/content/list reads per key per minute (apart from the request limit)
MAX_PROMPT_CHARS = 32_000
DEFAULT_SECONDS, DEFAULT_SIZE = "8", "1280x720"
ACTIVE = ("queued", "in_progress")

_ID = re.compile(r"video_[0-9a-f]{24}")
_SIZE = re.compile(r"\d{2,4}x\d{2,4}")
_DATA_IMAGE = re.compile(r"data:image/(?:png|jpeg|jpg|webp|gif);base64,", re.I)


# --- request parsing ---------------------------------------------------------------------------------------------
def _bad_image() -> ApiError:
    return ApiError(400, "invalid_image",
                    "'input_reference' PNG, JPEG, WEBP yoki GIF rasm bo'lishi kerak (fayl yoki data:image/...;base64,...).",
                    en="`input_reference` must be a PNG, JPEG, WEBP or GIF image: a file upload or a "
                       "data:image/...;base64,... URI.")


def parse_body(raw: bytes, content_type: str) -> dict:
    """JSON body, or multipart/form-data as the OpenAI SDK sends it (`input_reference` as a file)."""
    if not (content_type or "").lower().startswith("multipart/form-data"):
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_json", "So'rov tanasi to'g'ri JSON obyekt bo'lishi kerak.")
        return body
    body: dict = {}
    for name, data, part in gateway.multipart_parts(raw, content_type):
        if name == "input_reference":
            if data[:5].lower() == b"data:":     # a data URI sent as a plain form field
                body[name] = data.decode("ascii", "replace").strip()
                continue
            # The image's own bytes decide its type: a declared Content-Type could let anything through.
            mime = gateway._sniff_image(data, "")
            if not mime:
                raise _bad_image()
            body[name] = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
        elif name in ("model", "prompt", "seconds", "size"):
            body[name] = data.decode("utf-8", "replace")
    return body


def check_image(value) -> str | None:
    """Only inline images: a URL would make the cluster fetch whatever address a client names."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise _bad_image()
    m = _DATA_IMAGE.match(value)
    if not m:
        raise _bad_image()
    try:
        data = base64.b64decode(value[m.end():], validate=True)
    except (binascii.Error, ValueError):
        raise _bad_image()
    if not gateway._sniff_image(data, ""):
        raise _bad_image()
    return value


def parse_seconds(value) -> str:
    if value is None or value == "":
        return DEFAULT_SECONDS
    text = str(value).strip() if isinstance(value, (int, str)) and not isinstance(value, bool) else ""
    if not text.isdigit() or not 1 <= int(text) <= 60:
        raise ApiError(400, "invalid_seconds", "'seconds' 1 dan 60 gacha butun son bo'lishi kerak.",
                       en="`seconds` must be a whole number from 1 to 60.")
    return str(int(text))


def parse_size(value) -> str:
    if value is None or value == "":
        return DEFAULT_SIZE
    if not isinstance(value, str) or not _SIZE.fullmatch(value.strip()):
        raise ApiError(400, "invalid_size", "'size' KENGLIKxBALANDLIK ko'rinishida bo'lishi kerak, masalan 1280x720.",
                       en="`size` must be WIDTHxHEIGHT, for example 1280x720.")
    return value.strip()


def is_video_model(model) -> bool:
    return ((model["provider"] == "cluster" and model["upstream_name"] in VIDEO_UPSTREAMS)
            or ext_media.is_video_model(model))


def _owners(db: Database, user_id: int) -> bool:
    """The owner's own job (an admin account). Only these may use the reserve account, whose terms allow
    personal use only (cluster/server.py _reserve_clip)."""
    return db.scalar("SELECT role FROM users WHERE id=?", (user_id,)) == "admin"


def _video_model(db: Database, model_id) -> tuple[dict, str]:
    row_id, public_id = directions.resolve(model_id) if isinstance(model_id, str) and model_id else (None, model_id)
    row = db.one("SELECT * FROM models WHERE id=? AND enabled=1", (row_id,)) if row_id else None
    internal = isinstance(row_id, str) and (catalog.reserved_id(row_id) or (row is not None and catalog.internal_reserve(row)))
    if row is None or internal:
        names = ", ".join(r["id"] for r in db.all(
            "SELECT id, provider, upstream_name FROM models WHERE enabled=1 AND listed=1 ORDER BY id")
                          if is_video_model(r) and not catalog.reserved_id(r["id"]))
        missing = "The requested model" if internal else f"The model `{model_id}`"
        raise ApiError(404, "model_not_found", f"Model topilmadi. Video modellari: {names or '-'}.",
                       en=f"{missing} does not exist. Video models: {names or 'none'}.")
    if not is_video_model(row):
        raise ApiError(400, "unsupported_endpoint", "Bu model video yaratmaydi.",
                       en="This model does not generate videos. Use a video model with /v1/videos.")
    return dict(row), public_id


# --- job rows ----------------------------------------------------------------------------------------------------
def video_object(job: dict) -> dict:
    """The OpenAI Video object."""
    ended = job["completed_at"] if job["status"] in ("completed", "failed") else None
    return {"id": job["id"], "object": "video", "model": job["public_model"], "status": job["status"],
            "progress": job["progress"], "created_at": job["created_at"], "completed_at": ended,
            "expires_at": ended + FILE_TTL if ended and job["status"] == "completed" else None,
            "seconds": job["seconds"], "size": job["size"],
            "error": json.loads(job["error"]) if job["error"] else None}


def insert_job(db: Database, job: dict, *, monthly_limit: int | None, max_active: int) -> None:
    """Writes the job and holds its price in one transaction (wallet and monthly limit as in billing.reserve)."""
    with db.tx() as c:
        active = c.execute("SELECT COUNT(*) FROM video_jobs WHERE key_id=? AND status IN ('queued','in_progress') AND model<>'motion'",
                           (job["key_id"],)).fetchone()[0]
        if active >= max_active:
            raise billing.BillingError("too_many_concurrent",
                                       f"Bir kalitda bir vaqtda {max_active} tadan ortiq video bo'lishi mumkin emas.", 429)
        job["hold"] = 0 if job["free"] else job["price"]
        billing.hold_tx(c, user_id=job["user_id"], key_id=job["key_id"], money=job["hold"],
                        monthly_limit=monthly_limit, ts=job["created_at"])
        c.execute("""INSERT INTO video_jobs(id, user_id, key_id, model, public_model, upstream, prompt, input_image,
                         prompt_chars, status, progress, seconds, size, free, price, hold, ip, created_at)
                     VALUES (?,?,?,?,?,?,?,?,?,'queued',0,?,?,?,?,?,?,?)""",
                  (job["id"], job["user_id"], job["key_id"], job["model"], job["public_model"], job["upstream"],
                   job["prompt"], job["input_image"], job["prompt_chars"], job["seconds"], job["size"],
                   job["free"], job["price"], job["hold"], job["ip"], job["created_at"]))


def claim(db: Database, owner: str, limit: int) -> dict | None:
    """Oldest queued job -> in_progress for `owner`, if fewer than `limit` run gateway-wide."""
    if db.one("SELECT 1 FROM video_jobs WHERE status='queued' LIMIT 1") is None:
        return None   # the common case, answered without taking the write lock
    with db.tx() as c:
        if c.execute("SELECT COUNT(*) FROM video_jobs WHERE status='in_progress' AND model<>'motion'").fetchone()[0] >= limit:
            return None
        row = c.execute("SELECT id FROM video_jobs WHERE status='queued' ORDER BY seq LIMIT 1").fetchone()
        if row is None:
            return None
        job = c.execute("UPDATE video_jobs SET status='in_progress', started_at=?, owner=? WHERE id=? RETURNING *",
                        (now(), owner, row["id"])).fetchone()
    return dict(job)


def finish_job(db: Database, job_id: str, *, status_code: int, clip: bytes = b"", mime: str = "video/mp4",
               seconds: str | None = None, size: str | None = None, error: dict | None = None,
               label: str | None = None, latency_ms: int | None = None) -> dict | None:
    """Ends a job once: stores the clip and charges it (status 200), or fails it with nothing charged.

    The hold is released and billing.settle writes the usage row and ledger entry in the same
    transaction as the status change. Returns None when the job had already ended (a second
    call, or recover() got to it first), so a clip is never charged twice.
    """
    ok = status_code == 200
    ts = now()
    with db.tx() as c:
        row = c.execute("SELECT * FROM video_jobs WHERE id=?", (job_id,)).fetchone()
        if row is None or row["status"] not in ACTIVE:
            return None
        job = dict(row)
        billing.unhold_tx(c, user_id=job["user_id"], money=job["hold"], ts=ts)
        settled = billing.settle(
            db, request_id=job_id, user_id=job["user_id"], key_id=job["key_id"], model=job["model"],
            endpoint="videos", reserved=job["hold"], free=bool(job["free"]), price_in=0, price_out=job["price"],
            prompt_tokens=math.ceil(job["prompt_chars"] / gateway.CONTEXT_CHARS_PER_TOKEN),
            completion_tokens=CLIP_TOKENS, status_code=status_code, stream=False, estimated=True,
            latency_ms=latency_ms, error=None if ok else (label or (error or {}).get("code")), ip=job["ip"])
        if ok:
            c.execute("INSERT INTO video_files(job_id, mime, data, created_at) VALUES (?,?,?,?)", (job_id, mime, clip, ts))
            playground_media.attach_clip(c, job_id, mime, clip)  # Playground clips outlive the one-day file
        done = c.execute(
            """UPDATE video_jobs SET status=?, progress=?, hold=0, cost=?, error=?, seconds=?, size=?, completed_at=?,
                   prompt=NULL, input_image=NULL, owner=NULL WHERE id=? RETURNING *""",
            ("completed" if ok else "failed", 100 if ok else job["progress"], settled.cost,
             None if ok else json.dumps(error, ensure_ascii=False), seconds or job["seconds"], size or job["size"],
             ts, job_id)).fetchone()
    return dict(done)


def store_render(db: Database, *, job_id: str, user_id: int, key_id: int | None, model: str, source_chars: int,
                 seconds: str, size: str, clip: bytes, owner: str, ip: str | None, latency_ms: int) -> dict | None:
    """Keeps a clip made outside the queue (the motion renderer, app/media_tools.py) as a finished,
    free job: same storage, expiry, /v1/videos listing and usage row as a queued clip. The row is
    written as in_progress under this process, so the queue worker never claims it."""
    start_render(db, job_id=job_id, user_id=user_id, key_id=key_id, model=model, source_chars=source_chars, seconds=seconds,
                 size=size, owner=owner, ip=ip)
    return finish_job(db, job_id, status_code=200, clip=clip, seconds=seconds, size=size, latency_ms=latency_ms)


def start_render(db: Database, *, job_id: str, user_id: int, key_id: int | None, model: str, source_chars: int, seconds: str,
                 size: str, owner: str, ip: str | None) -> None:
    """The row of a clip that is being made outside the queue; finish_job() ends it."""
    ts = now()
    with db.tx() as c:
        c.execute("""INSERT INTO video_jobs(id, user_id, key_id, model, public_model, upstream, prompt_chars, status,
                         progress, seconds, size, free, price, hold, owner, ip, created_at, started_at)
                     VALUES (?,?,?,?,?,?,?,'in_progress',0,?,?,1,0,0,?,?,?,?)""",
                  (job_id, user_id, key_id, model, model, model, source_chars, seconds, size, owner, ip, ts, ts))


def set_progress(db: Database, job_id: str, percent: int) -> None:
    with db.tx() as c:
        c.execute("UPDATE video_jobs SET progress=? WHERE id=? AND status='in_progress'", (percent, job_id))


def adopt_renders(db: Database, owner: str) -> list[dict]:
    """The motion videos whose app process is gone (a restart), taken over: the renderer still draws them."""
    with db.tx() as c:
        return [dict(r) for r in c.execute(
            """UPDATE video_jobs SET owner=? WHERE model='motion' AND status='in_progress' AND NOT EXISTS (
                   SELECT 1 FROM app_instances i WHERE i.owner = video_jobs.owner AND i.last_seen >= ?)
               RETURNING id, created_at""", (owner, now() - billing.LEASE_STALE_SECONDS)).fetchall()]


def recover(db: Database) -> int:
    """Fails jobs that will never finish: in_progress under an app process that is gone (restart,
    crash) and queued ones that waited past QUEUE_LIMIT. Their hold is released, nothing charged."""
    ts = now()
    rows = db.all(
        """SELECT id, status FROM video_jobs v
           WHERE (status='in_progress' AND (model<>'motion' OR created_at < ?) AND NOT EXISTS (
                     SELECT 1 FROM app_instances i WHERE i.owner = v.owner AND i.last_seen >= ?))
              OR (status='queued' AND created_at < ?)""",
        (ts - QUEUE_LIMIT, ts - billing.LEASE_STALE_SECONDS, ts - QUEUE_LIMIT))
    for r in rows:
        if r["status"] == "in_progress":
            finish_job(db, r["id"], status_code=503, label="video_interrupted",
                       error={"code": "generation_interrupted",
                              "message": "The gateway restarted while this video was being generated. "
                                         "You were not charged; create it again."})
        else:
            finish_job(db, r["id"], status_code=503, label="queue_timeout",
                       error={"code": "queue_timeout",
                              "message": "The video waited too long in the queue and was cancelled. "
                                         "You were not charged; create it again."})
    return len(rows)


def purge_files(db: Database) -> int:
    """Deletes clips past their expires_at (gateway.janitor). The job rows stay as receipts."""
    with db.tx() as c:
        return c.execute("DELETE FROM video_files WHERE created_at < ?", (now() - FILE_TTL,)).rowcount


# --- worker ------------------------------------------------------------------------------------------------------
def wake(state) -> None:
    event = getattr(state, "video_wakeup", None)
    if event is not None:
        event.set()


def _max_concurrent(settings: dict) -> int:
    try:
        return max(0, int(settings.get("video_max_concurrent") or 0))
    except ValueError:
        return 2


async def start_jobs(app, running: set) -> int:
    """Claims queued jobs while there is room and runs each in its own task. Returns how many started."""
    state = app.state
    limit = _max_concurrent(await run_in_threadpool(state.db.get_settings))
    started = 0
    while len(running) < limit:
        job = await run_in_threadpool(claim, state.db, state.instance_id, limit)
        if job is None:
            break
        task = asyncio.create_task(process(app, job))
        running.add(task)
        task.add_done_callback(running.discard)
        started += 1
    return started


async def worker(app) -> None:
    """Runs the video queue for this app process. Several processes may run it: claim() is serialized
    in the database and video_max_concurrent counts jobs across all of them."""
    state = app.state
    state.video_wakeup = asyncio.Event()
    running: set[asyncio.Task] = set()
    last_recover = 0.0
    try:
        while True:
            state.video_wakeup.clear()
            try:
                if time.monotonic() - last_recover >= RECOVER_EVERY:
                    last_recover = time.monotonic()
                    n = await run_in_threadpool(recover, state.db)
                    if n:
                        log.warning("failed %d abandoned video job(s)", n)
                await start_jobs(app, running)
            except Exception as e:
                log.warning("video worker: %s", type(e).__name__)
            try:
                await asyncio.wait_for(state.video_wakeup.wait(), IDLE_WAIT)
            except asyncio.TimeoutError:
                pass
    finally:
        for t in list(running):
            t.cancel()


def _failure(status_code: int, code: str, message: str, label: str | None = None) -> dict:
    return {"status_code": status_code, "error": {"code": code, "message": message}, "label": label or code}


async def enhance_prompt(state, settings: dict, prompt: str) -> str:
    """The pro model's richer prompt (app/prompt_boost.py); the original prompt on any failure."""
    return await prompt_boost.enhance(state, settings, prompt, ENHANCE_SYSTEM)


async def _render_external(state, settings: dict, job: dict) -> dict:
    """The external source's clip model (app/ext_media.py): a task it renders, then the file."""
    try:
        clip = await ext_media.render_video(state.ext_http, settings, job["upstream"], job["prompt"], job["size"],
                                            job["input_image"])
    except ApiError as e:
        out = ext_media.plan_out(e)
        if out:
            await run_in_threadpool(media_plan.hide, state.db, job["upstream"])
        return _failure(e.status, e.code, f"{e.body(english=True)['error']['message']} You were not charged.",
                        "external:plan_out" if out else f"external:{e.code}")
    except httpx.HTTPError as e:
        return _failure(502, "upstream_error", "The connection to the video model failed. You were not charged.",
                        f"upstream_error: {type(e).__name__}")
    if not clip:
        return _failure(502, "upstream_failed", "The video model returned no video. You were not charged.", "empty_video")
    return {"status_code": 200, "clip": clip, "mime": "video/mp4", "seconds": ext_media.VIDEO_SECONDS,
            "size": job["size"]}


def _elsewhere(failure: dict, code: str = "", message: str = "") -> dict:
    """Marks a failure of the main model's accounts, which another source may still draw. Not "generation_failed"
    after the drawing began: no reason is given there, and a description it refused must not be tried elsewhere."""
    failure["elsewhere"] = code in ("", "server_busy", "model_unavailable", "timeout") or message.startswith(NOT_STARTED)
    return failure


async def _render(state, job: dict) -> dict:
    """Makes the clip. Returns finish_job() arguments for success or failure."""
    settings = await run_in_threadpool(state.db.get_settings)
    if job["upstream"] in ext_media.VIDEO_UPSTREAMS:
        return await _render_external(state, settings, job)
    # The owner's subscription (2026-12-29): first until a set day, after it the first backup. As a backup it is
    # asked before the owner's small reserve accounts; the cluster asks those itself, so they are left out of
    # the cluster's first try and get a second one.
    asked = capacity.media_first(settings) and video_omni.ready(settings)
    if asked:
        try:
            clip = await _render_omni(state, settings, job, video_omni.FIRST_TIMEOUT)
        except video_omni.Refused:
            return _failure(400, "content_refused", "The video model refused this description. Change it and try again. "
                            "You were not charged.", "omni_400:content_refused")
        except video_omni.Late:
            clip = None         # the usual source draws it: slower, but the person gets the clip
        if clip:
            return clip
    backup = not asked and video_omni.ready(settings)
    outcome = await _render_cluster(state, settings, job, reserve=not backup)
    if backup and outcome.get("elsewhere"):
        try:
            clip = await _render_omni(state, settings, job)
        except (video_omni.Refused, video_omni.Late):
            outcome.pop("elsewhere")
            return outcome
        if clip:
            return clip
        if await run_in_threadpool(_owners, state.db, job["user_id"]):
            outcome = await _render_cluster(state, settings, job)
    if outcome.pop("elsewhere", False) and video_reserve.ready(settings):
        # The reserve's model wants a detailed English description, whichever model was asked for
        prompt = await enhance_prompt(state, settings, job["prompt"])
        clip = await video_reserve.render(state.ext_http, settings, prompt=prompt, size=job["size"],
                                          seconds=int(job["seconds"]), image=job["input_image"])
        return clip or outcome
    return outcome


async def _render_omni(state, settings: dict, job: dict, timeout: float = video_omni.TIMEOUT) -> dict | None:
    prompt = await enhance_prompt(state, settings, job["prompt"])
    return await video_omni.render(state.ext_http, settings, prompt=prompt, size=job["size"], seconds=int(job["seconds"]),
                                   image=job["input_image"], timeout=timeout)


async def _render_cluster(state, settings: dict, job: dict, reserve: bool = True) -> dict:
    """Asks the cluster for the clip. `reserve`: the owner's clip may be drawn on the owner's reserve accounts."""
    # Same client and auth as cluster chat requests. The cluster semaphore is not taken: a clip
    # holds its slot for minutes and chat would queue behind it; video_max_concurrent bounds videos.
    client, base, headers, _sem = gateway._target(state, {"provider": "cluster"}, settings)
    if not base:
        return _elsewhere(_failure(503, "model_unavailable", "The video model is unavailable right now. You were not charged."))
    prompt = job["prompt"]
    if job["upstream"] == PRO_UPSTREAM:
        prompt = await enhance_prompt(state, settings, prompt)
    payload = {"model": job["upstream"], "prompt": prompt, "image": job["input_image"],
               "seconds": int(job["seconds"]), "size": job["size"]}
    timeout = UPSTREAM_TIMEOUT
    if reserve and await run_in_threadpool(_owners, state.db, job["user_id"]):
        payload["reserve"] = True
        timeout += RESERVE_TIMEOUT
    try:
        resp = await client.post(f"{base}/videos/generations", json=payload, headers=headers,
                                 timeout=httpx.Timeout(timeout, connect=5.0))
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _elsewhere(_failure(503, "model_offline", "The video model is offline. You were not charged.", "upstream_unavailable"))
    except httpx.TimeoutException:
        return _failure(504, "upstream_timeout", "The video model did not finish in time. You were not charged.")
    except httpx.HTTPError as e:
        return _failure(502, "upstream_error", "The connection to the video model failed. You were not charged.",
                        f"upstream_error: {type(e).__name__}")
    if resp.status_code != 200:
        model = {"upstream_name": job["upstream"], "public_id": job["public_model"]}
        status, code, _uz, _headers, message = gateway.upstream_error(resp, resp.content, model)
        try:
            error = resp.json()["error"]
            own = str(error.get("code") or "-"), str(error.get("message") or "")
        except (ValueError, KeyError, TypeError, AttributeError):
            own = "-", ""
        if own[0] == "content_refused":
            # Said in full: the person, or the chat model that wrote the description, can only fix what it knows
            return _failure(400, "content_refused", f"{own[1]} You were not charged.", "upstream_400:content_refused")
        return _elsewhere(_failure(status, code, message, f"upstream_{resp.status_code}:{code}"), *own)
    try:
        item = resp.json()["data"][0]
        clip = base64.b64decode(item["b64_mp4"], validate=True)
    except (ValueError, KeyError, IndexError, TypeError, binascii.Error):
        item, clip = {}, b""
    if not clip:
        return _failure(502, "upstream_failed", "The video model returned no video. You were not charged.", "empty_video")
    mime = item.get("mime_type") if isinstance(item.get("mime_type"), str) else ""
    seconds = item.get("seconds")
    size = item.get("size")
    return {"status_code": 200, "clip": clip, "mime": mime if mime.startswith("video/") else "video/mp4",
            "seconds": str(seconds) if isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0 else None,
            "size": size if isinstance(size, str) and _SIZE.fullmatch(size) else None}


async def process(app, job: dict) -> dict | None:
    """Runs one claimed job to the end. Awaitable directly (tests) or as a worker task."""
    state = app.state
    t0 = time.monotonic()
    try:
        outcome = await _render(state, job)
    except asyncio.CancelledError:
        raise   # shutdown: the job stays in_progress and recover() fails it on the next start
    except Exception as e:
        log.warning("video %s failed: %s", job["id"], type(e).__name__)
        outcome = _failure(500, "internal_error", "The video could not be generated. You were not charged.")
    try:
        with anyio.CancelScope(shield=True):
            return await run_in_threadpool(finish_job, state.db, job["id"],
                                           latency_ms=int((time.monotonic() - t0) * 1000), **outcome)
    finally:
        wake(state)   # a slot is free: the next queued job can start


# --- routes ------------------------------------------------------------------------------------------------------
async def _admit(request: Request, key: dict, job_id: str, ctx: dict) -> dict:
    state = request.app.state
    cfg = state.config
    hard_limit = max(cfg.max_body_bytes, cfg.max_multimodal_bytes)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > hard_limit:
        raise ApiError(413, "request_too_large", "So'rov hajmi juda katta.")
    raw = await request.body()
    if len(raw) > hard_limit:
        raise ApiError(413, "request_too_large", "So'rov hajmi juda katta.")
    body = parse_body(raw, request.headers.get("content-type", ""))
    image = check_image(body.get("input_reference"))
    # Only a request with a reference image may have a large body (as for chat attachments)
    if len(raw) > cfg.max_body_bytes and not image:
        raise ApiError(413, "request_too_large", "So'rov hajmi juda katta.")
    model_id = body.get("model")
    ctx["model"] = model_id if isinstance(model_id, str) and model_id else "-"
    return await queue(state, key, job_id=job_id, model_id=model_id, prompt=body.get("prompt"), image=image,
                       seconds_given=body.get("seconds"), size_given=body.get("size"), ip=client_ip(request))


async def queue(state, key: dict, *, job_id: str, model_id, prompt, image: str | None, seconds_given, size_given,
                ip: str | None) -> dict:
    """Checks a clip request, holds its price and queues it. Shared by POST /v1/videos and the
    chat models' generate_video tool (app/media_tools.py). The caller wakes the worker."""
    db: Database = state.db
    cfg = state.config
    model, public_id = await run_in_threadpool(_video_model, db, model_id)
    if not isinstance(prompt, str) or not prompt.strip():
        raise ApiError(400, "invalid_prompt", "'prompt' berilmagan.")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ApiError(400, "invalid_prompt", f"'prompt' {MAX_PROMPT_CHARS} belgidan oshmasligi kerak.",
                       en=f"`prompt` must be at most {MAX_PROMPT_CHARS} characters.")
    seconds, size = parse_seconds(seconds_given), parse_size(size_given)
    settings = await run_in_threadpool(db.get_settings)
    external = ext_media.is_video_model(model)
    if external:
        # Fixed shape: 5 s, 720p, landscape or portrait. A picture only for a model that starts
        # from one (first frame or reference), and there it is required.
        if ext_media.video_image(model["upstream_name"]):
            if not image:
                raise ApiError(400, "image_required", "Bu model uchun 'input_reference' rasm kerak.",
                               en="This model needs a picture in `input_reference`.")
        elif image:
            raise ApiError(400, "unsupported_feature", "Bu model rasmdan video yaratmaydi.",
                           en="This model does not take a reference image.")
        if seconds_given not in (None, "") and seconds != ext_media.VIDEO_SECONDS:
            raise ApiError(400, "invalid_seconds", f"Bu model uchun 'seconds' faqat {ext_media.VIDEO_SECONDS}.",
                           en=f"`seconds` for this model must be {ext_media.VIDEO_SECONDS}.")
        if size not in ext_media.VIDEO_RATIOS:
            sizes = ", ".join(ext_media.VIDEO_RATIOS)
            raise ApiError(400, "invalid_size", f"Bu model uchun 'size': {sizes}.",
                           en=f"`size` for this model must be one of: {sizes}.")
        seconds = ext_media.VIDEO_SECONDS
    if not (settings.get("external_base_url" if external else "cluster_base_url") or "").strip():
        raise ApiError(503, "model_unavailable", "Bu model hozircha mavjud emas.", "server_error")
    # Clips that keep failing switch the model off for a while (app/model_gate.py): refused here,
    # before a hold is taken and before the job waits in the queue for the same failure.
    gate = await run_in_threadpool(model_gate.state, db, model, settings)
    # The owner's clip goes through: the reserve may draw it while the usual accounts cannot.
    if gate and (external or not await run_in_threadpool(_owners, db, key["user_id"])):
        raise model_gate.refusal(gate)
    free_mode = settings.get("free_mode") == "1"
    job = {"id": job_id, "user_id": key["user_id"], "key_id": key["id"], "model": model["id"],
           "public_model": public_id, "upstream": model["upstream_name"], "prompt": prompt, "input_image": image,
           "prompt_chars": len(prompt), "status": "queued", "progress": 0, "seconds": seconds, "size": size,
           "error": None, "free": int(bool(key["free"])),
           "price": 0 if free_mode else billing.cost_for(CLIP_TOKENS, model["price_out_per_1m"]),
           "ip": ip, "created_at": now(), "completed_at": None}
    try:
        await run_in_threadpool(insert_job, db, job, monthly_limit=key["monthly_limit"], max_active=cfg.per_key_concurrent)
    except billing.BillingError as e:
        raise ApiError(e.status, e.code, e.message, "insufficient_quota" if e.status == 402 else "rate_limit_error")
    return job


@router.post("/videos")
async def create_video(request: Request):
    state = request.app.state
    job_id = "video_" + uuid.uuid4().hex[:24]
    key = await run_in_threadpool(gateway.lookup_key, state.db, request)
    ctx = {"model": "-", "stream": False}
    try:
        await gateway.check_rate(request, key)
        job = await _admit(request, key, job_id, ctx)
    except ApiError as exc:
        exc.headers = {**exc.headers, "X-Request-Id": job_id}
        await gateway._log_rejection(state, key, job_id, "videos", ctx, exc, client_ip(request))
        raise
    wake(state)
    return JSONResponse(video_object(job), headers={"X-Request-Id": job_id})


async def _reader(request: Request) -> dict:
    """Key check for status, content and list reads. They get their own per-key window: an SDK
    polls every second or two while a clip renders, and that must not eat the key's request limit."""
    state = request.app.state
    key = await run_in_threadpool(gateway.lookup_key, state.db, request)
    ok, retry = state.video_poll.allow(key["id"], POLL_RPM)
    if not ok:
        raise ApiError(429, "rate_limit_exceeded",
                       f"Daqiqasiga {POLL_RPM} ta so'rov chegarasi oshdi. {retry} soniyadan keyin urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry)},
                       en=f"Rate limit of {POLL_RPM} video status reads per minute exceeded. Try again in {retry} s.")
    return key


def _not_found() -> ApiError:
    return ApiError(404, "video_not_found", "Video topilmadi.", en="No video with this id was found.")


def _own_job(db: Database, video_id: str, user_id: int) -> dict:
    row = db.one("SELECT * FROM video_jobs WHERE id=? AND user_id=?", (video_id, user_id)) if _ID.fullmatch(video_id) else None
    if row is None:
        raise _not_found()
    return dict(row)


@router.get("/videos")
async def list_videos(request: Request, limit: int = 20, after: str | None = None, order: str = "desc"):
    key = await _reader(request)
    db: Database = request.app.state.db
    limit = min(max(limit, 1), 50)
    desc = order != "asc"
    where, args = "user_id=?", [key["user_id"]]
    if after:
        cursor = await run_in_threadpool(_own_job, db, after, key["user_id"])
        where += " AND seq < ?" if desc else " AND seq > ?"
        args.append(cursor["seq"])
    rows = await run_in_threadpool(
        db.all, f"SELECT * FROM video_jobs WHERE {where} ORDER BY seq {'DESC' if desc else 'ASC'} LIMIT ?",
        (*args, limit + 1))
    data = [video_object(dict(r)) for r in rows[:limit]]
    return {"object": "list", "data": data, "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None, "has_more": len(rows) > limit}


@router.get("/videos/{video_id}")
async def retrieve_video(video_id: str, request: Request):
    key = await _reader(request)
    return video_object(await run_in_threadpool(_own_job, request.app.state.db, video_id, key["user_id"]))


@router.get("/videos/{video_id}/content")
async def video_content(video_id: str, request: Request, variant: str = "video"):
    key = await _reader(request)
    if variant != "video":
        raise ApiError(400, "invalid_request", "Faqat variant=video mavjud.", en="Only variant=video is available.")
    db: Database = request.app.state.db
    job = await run_in_threadpool(_own_job, db, video_id, key["user_id"])
    if job["status"] != "completed":
        raise ApiError(404, "video_not_ready", "Video hali tayyor emas.",
                       en=f"The video is not ready: its status is {job['status']}.")
    row = await run_in_threadpool(db.one, "SELECT mime, data FROM video_files WHERE job_id=?", (video_id,))
    if row is None or job["completed_at"] + FILE_TTL <= now():
        raise ApiError(404, "video_expired", "Video muddati tugagan va o'chirilgan.",
                       en="The video has expired and was deleted.")
    return Response(bytes(row["data"]), media_type=row["mime"],
                    headers={"Content-Disposition": f'attachment; filename="{video_id}.mp4"'})


# --- links without a key (2026-12-17) -----------------------------------------------------------------------------
# A chat model that made a clip (app/media_tools.py) gives the user a link to open in a browser,
# where there is no API key. The link names one clip and carries its expiry and an HMAC; it works
# until the clip is purged (FILE_TTL) and opens nothing else.
_MEDIA_NAME = re.compile(r"(video_[0-9a-f]{24})\.mp4")
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")
_LINK_KEY: bytes | None = None


def _link_key() -> bytes:
    """Derived from SF_KEY_SECRET, so links survive a restart and work on every app process.
    Without it (development, tests) a per-process key: links last until the process ends."""
    global _LINK_KEY
    if _LINK_KEY is None:
        secret = os.getenv("SF_KEY_SECRET", "").strip()
        _LINK_KEY = (hashlib.sha256(b"media-link\x00" + secret.encode()).digest() if secret
                     else secrets.token_bytes(32))
    return _LINK_KEY


def _media_sig(job_id: str, expires: int) -> str:
    return hmac.new(_link_key(), f"{job_id}.{expires}".encode(), hashlib.sha256).hexdigest()[:32]


def media_link(job_id: str, completed_at: int) -> str:
    """The clip's public URL, valid until the clip is purged."""
    expires = int(completed_at) + FILE_TTL
    return f"{branding.API_URL or '/v1'}/media/{job_id}.mp4?e={expires}&s={_media_sig(job_id, expires)}"


_SOON = {"uz": ("Video tayyorlanmoqda", "Bu sahifa video tayyor bo'lishi bilan uni o'zi ochadi."),
         "ru": ("Видео готовится", "Страница сама откроет видео, как только оно будет готово."),
         "en": ("Your video is being made", "This page opens the video by itself as soon as it is ready.")}


def _soon(request: Request) -> Response:
    """What a browser shows for a link opened early: a page that turns into the video."""
    wanted = request.headers.get("accept-language", "").lower()
    language = min(_SOON, key=lambda k: wanted.find(k) if k in wanted else 999)
    title, text = _SOON[language if language in wanted else "uz"]
    return Response(f"""<!doctype html><html lang="{language}"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta http-equiv="refresh" content="15"><title>{title}</title><style>body{{margin:0;min-height:100vh;display:grid;place-content:center;
text-align:center;font:17px/1.5 system-ui,sans-serif;background:#14171c;color:#e9ecf1;padding:24px}}h1{{font-size:24px;margin:22px 0 6px}}
p{{margin:0;color:#a7b0bd}}i{{width:38px;height:38px;margin:auto;border:3px solid #3a424e;border-top-color:#e9ecf1;border-radius:50%;
animation:a 1s linear infinite}}@keyframes a{{to{{transform:rotate(1turn)}}}}@media(prefers-reduced-motion:reduce){{i{{animation-duration:6s}}}}</style>
<i></i><h1>{title}</h1><p>{text}</p></html>""", status_code=202, media_type="text/html",
                    headers={"Cache-Control": "no-store", "Retry-After": "15"})


@router.get("/media/{name}")
async def media_file(name: str, request: Request, e: str = "", s: str = ""):
    match = _MEDIA_NAME.fullmatch(name)
    expires = int(e) if e.isdigit() and len(e) <= 12 else 0
    if not match or not expires or not hmac.compare_digest(s.encode(), _media_sig(match[1], expires).encode()):
        raise ApiError(404, "not_found", "Fayl topilmadi.", en="No such file.")
    if expires <= now():
        raise ApiError(410, "link_expired", "Havola muddati tugagan.", en="This link has expired.")
    db: Database = request.app.state.db
    # Size first: a seek reads only its bytes, not the whole clip (substring of bytea)
    row = await run_in_threadpool(db.one, "SELECT mime, length(data) AS size FROM video_files WHERE job_id=?", (match[1],))
    if row is None:
        job = await run_in_threadpool(db.one, "SELECT status FROM video_jobs WHERE id=?", (match[1],))
        if job is not None and job["status"] in ACTIVE and "text/html" in request.headers.get("accept", ""):
            return _soon(request)
        if job is not None and job["status"] in ACTIVE:
            raise ApiError(409, "video_not_ready", "Video hali tayyorlanmoqda. Bir necha daqiqadan keyin qayta oching.",
                           headers={"Retry-After": "60"},
                           en="The video is still being made. Open the link again in a few minutes.")
        if job is not None and job["status"] == "failed":
            raise ApiError(404, "video_failed", "Video yaratilmadi (pul yechilmadi).",
                           en="The video could not be made. You were not charged.")
        raise ApiError(410, "link_expired", "Fayl o'chirilgan.", en="The file has expired and was deleted.")
    size = int(row["size"])
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600",
               "Content-Disposition": f'inline; filename="{name}"', "X-Content-Type-Options": "nosniff"}
    # One byte range, as browsers ask for while playing and seeking (Safari plays nothing without it)
    rng = _RANGE.fullmatch((request.headers.get("range") or "").strip())
    if rng and (rng[1] or rng[2]):
        if rng[1]:
            start, end = int(rng[1]), min(int(rng[2]) if rng[2] else size - 1, size - 1)
        else:
            start, end = max(0, size - int(rng[2])), size - 1
        if start >= size or start > end:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        part = await run_in_threadpool(db.scalar, "SELECT substring(data FROM ? FOR ?) FROM video_files WHERE job_id=?",
                                       (start + 1, end - start + 1, match[1]))
        return Response(bytes(part or b""), status_code=206, media_type=row["mime"],
                        headers={**headers, "Content-Range": f"bytes {start}-{end}/{size}"})
    data = await run_in_threadpool(db.scalar, "SELECT data FROM video_files WHERE job_id=?", (match[1],))
    return Response(bytes(data or b""), media_type=row["mime"], headers=headers)
