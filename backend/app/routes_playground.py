"""API playground inside the user's panel (2026-11-12).

A signed-in user tries listed models from the browser, paid from their own balance.
The request goes through the same gateway pipeline as /v1/chat/completions (holds,
billing, rate limits, routing, fallbacks), authenticated by the portal session:

  * each user gets one hidden key of kind 'playground' (created on first use). Its
    secret is discarded at creation and the bearer lookup only accepts kind 'api', so
    the key cannot be used from outside; it exists so usage, limits and the ledger
    work exactly as for any other key, and the usage page shows it as "Playground";
  * the portal's CSRF guard (custom header, same-origin cookie) applies;
  * the body permits text and a single bounded inline image, without tool definitions.
    Only listed models are allowed. The key has its own requests-per-minute limit.
"""
from __future__ import annotations

import json
import logging
import uuid
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import catalog, directions, gateway, image_jobs, playground_media, security, videos
from .common import FALLBACK_SUFFIX, HOP_MARKS, MAX_HOPS, ApiError, client_ip, csrf_guard, hop_ids, require_user
from .db import Database, now

log = logging.getLogger("gateway.playground")

router = APIRouter(prefix="/portal/playground", dependencies=[Depends(csrf_guard)], tags=["playground"])

PLAYGROUND_RPM = 20            # requests per minute on the playground key
MAX_MESSAGES = 40
MAX_MESSAGE_CHARS = 32_000
MAX_IMAGE_BASE64 = 4 * ((1024 * 1024 + 2) // 3) + 32
MAX_TOTAL_CHARS = 60_000
MAX_OUTPUT_TOKENS = 4096
REQUEST_ID = re.compile(r"^req_[0-9a-f]{24}(" + re.escape(FALLBACK_SUFFIX) + f"){{0,{MAX_HOPS}}}$")


class TextPart(BaseModel):
    type: Literal["text"]
    text: str = Field(max_length=MAX_MESSAGE_CHARS)


class InlineImage(BaseModel):
    url: str = Field(max_length=MAX_IMAGE_BASE64,
                     pattern=r"^data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$")


class ImagePart(BaseModel):
    type: Literal["image_url"]
    image_url: InlineImage


ContentPart = Annotated[TextPart | ImagePart, Field(discriminator="type")]


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: Annotated[str, Field(max_length=MAX_MESSAGE_CHARS)] | Annotated[list[ContentPart], Field(min_length=1, max_length=2)]

    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        return "\n".join(part.text for part in self.content if isinstance(part, TextPart))

    def image_count(self) -> int:
        return sum(isinstance(part, ImagePart) for part in self.content) if isinstance(self.content, list) else 0


class ChatIn(BaseModel):
    model: str = Field(min_length=1, max_length=80)
    messages: list[Message] = Field(min_length=1, max_length=MAX_MESSAGES)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)
    reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    stream: bool = True


def playground_key(db: Database, user_id: int) -> int:
    row = db.one("SELECT id FROM api_keys WHERE user_id=? AND kind='playground' AND status='active' ORDER BY id DESC LIMIT 1",
                 (user_id,))
    if row is not None:
        return row["id"]
    _raw, prefix, last4, digest = security.new_api_key()   # the secret is never stored or shown
    with db.tx() as c:
        row = c.execute("SELECT id FROM api_keys WHERE user_id=? AND kind='playground' AND status='active' ORDER BY id DESC LIMIT 1",
                        (user_id,)).fetchone()
        if row:
            return row["id"]
        cur = c.execute("""INSERT INTO api_keys(user_id, name, prefix, last4, key_hash, rpm_limit, kind, created_at)
                           VALUES (?,?,?,?,?,?,'playground',?)""",
                        (user_id, "Playground", prefix, last4, digest, PLAYGROUND_RPM, now()))
    return int(cur.lastrowid)


def _listed(db: Database, model_id: str) -> bool:
    row_id, _ = directions.resolve(model_id)
    return not catalog.reserved_id(row_id) and db.one(
        "SELECT 1 FROM models WHERE id=? AND enabled=1 AND listed=1", (row_id,)
    ) is not None


@router.post("/chat")
async def chat(body: ChatIn, request: Request, user=Depends(require_user)):
    db: Database = request.app.state.db
    if sum(len(m.text()) for m in body.messages) > MAX_TOTAL_CHARS:
        raise ApiError(413, "request_too_large", "Suhbat juda uzun. Yangi suhbat boshlang.")
    images = sum(m.image_count() for m in body.messages)
    if images > 1 or any(m.image_count() and m.role != "user" for m in body.messages):
        raise ApiError(400, "invalid_image", "Foydalanuvchi xabariga bitta rasm biriktirish mumkin.")
    last = body.messages[-1]
    if last.role != "user" or not (last.text().strip() or last.image_count()):
        raise ApiError(400, "invalid_request", "Oxirgi xabar foydalanuvchidan bo'lishi kerak.")
    row_id, _ = directions.resolve(body.model)
    row = await run_in_threadpool(db.one, "SELECT * FROM models WHERE id=? AND enabled=1 AND listed=1", (row_id,))
    if not row or catalog.internal_reserve(row):
        raise ApiError(404, "model_not_found", "Model topilmadi.")
    if images and not catalog.supports_vision(row):
        raise ApiError(400, "unsupported_feature", "Bu model rasmlarni tahlil qila olmaydi.")
    key_id = await run_in_threadpool(playground_key, db, user["id"])
    payload = body.model_dump(exclude_none=True)
    if body.stream:
        payload["stream_options"] = {"include_usage": True}
    request.state.translated_body = json.dumps(payload, ensure_ascii=False).encode()
    request.state.playground_key_id = key_id
    return await gateway.proxy(request, "chat/completions")


@router.get("/receipt/{request_id}")
def receipt(request_id: str, request: Request, user=Depends(require_user)):
    """What one playground answer cost, read from the caller's own usage rows."""
    if not REQUEST_ID.match(request_id):
        raise ApiError(400, "invalid_request", "Noto'g'ri so'rov.")
    db: Database = request.app.state.db
    base = request_id[:28]   # "req_" + 24 hex; the rest is the fallback hops' suffix
    rows = db.all(f"""SELECT model, status_code, prompt_tokens, completion_tokens, cost, latency_ms, ttfb_ms, attribution
                     FROM usage_logs WHERE user_id=? AND request_id IN ({HOP_MARKS}) ORDER BY id""",
                  (user["id"], *hop_ids(base)))
    if not rows:
        return {"ready": False}
    last = rows[-1]
    try:
        routed = json.loads(last["attribution"] or "{}").get("route_model")
    except ValueError:
        routed = None
    if routed and not db.one("SELECT 1 FROM models WHERE id=? AND listed=1", (routed,)):
        routed = None   # a hidden stand-in (OR, the key pool, *-zaxira) is never named to the client
    wallet = db.one("SELECT balance FROM wallets WHERE user_id=?", (user["id"],))
    return {
        "ready": True, "model": last["model"], "routed_model": routed, "status_code": last["status_code"],
        "prompt_tokens": last["prompt_tokens"], "completion_tokens": last["completion_tokens"],
        "cost": sum(r["cost"] for r in rows), "latency_ms": last["latency_ms"], "ttfb_ms": last["ttfb_ms"],
        "balance": wallet["balance"] if wallet else 0,
    }


# --- video (2026-11-12): the same /v1/videos jobs, through the session and the hidden playground key ----------
async def _as_playground(request: Request, user: dict) -> None:
    request.state.playground_key_id = await run_in_threadpool(playground_key, request.app.state.db, user["id"])


@router.post("/videos")
async def create_video(request: Request, user=Depends(require_user)):
    """Queues a clip paid from the user's balance (body as for POST /v1/videos: model, prompt, size,
    optional input_reference data URI). The job is the same row the public API uses."""
    await _as_playground(request, user)
    resp = await videos.create_video(request)
    job_id = resp.headers.get("X-Request-Id")
    if resp.status_code == 200 and job_id:
        try:
            body = await request.json()
            await run_in_threadpool(
                playground_media.record_video, request.app.state.db, user["id"], job_id=job_id,
                model=str(body.get("model") or "")[:80], prompt=str(body.get("prompt") or "")[:4000],
                size=str(body.get("size") or "")[:20] or None, edited=bool(body.get("input_reference")))
        except Exception:  # the clip is queued and paid for; a missing history row must not fail it
            log.exception("playground history: video %s not recorded", job_id)
    return resp


@router.get("/videos/{video_id}")
async def video_status(video_id: str, request: Request, user=Depends(require_user)):
    await _as_playground(request, user)
    return await videos.retrieve_video(video_id, request)


@router.get("/videos/{video_id}/content")
async def video_file(video_id: str, request: Request, user=Depends(require_user)):
    await _as_playground(request, user)
    return await videos.video_content(video_id, request)


# --- images (2026-11-12): /v1/images/generations through the session, same billing as the API ----------------
IMAGE_SIZES = Literal["1024x1024", "1536x1024", "1024x1536", "1792x1024", "1024x1792", "1536x1152", "1152x1536"]
_IMAGE_DATA_URI = re.compile(r"data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+")


class ImageIn(BaseModel):
    model: str = Field(min_length=1, max_length=80)
    prompt: str = Field(min_length=1, max_length=4000)
    size: IMAGE_SIZES | None = None
    # img2img: the picture to change, as a data URI (10 MB file -> ~14 MB of base64)
    image: str | None = Field(default=None, max_length=14_500_000)


class ImageJobIn(ImageIn):
    operation_id: uuid.UUID | None = None


async def _image_payload(body: ImageIn, db: Database):
    if not await run_in_threadpool(_listed, db, body.model):
        raise ApiError(404, "model_not_found", "Model topilmadi.")
    prompt = body.prompt.strip()
    if not prompt:
        raise ApiError(400, "invalid_prompt", "Tasvir yozing.", en="Write an image prompt.")
    payload = {"model": body.model, "prompt": prompt, "n": 1}
    if body.size:
        payload["size"] = body.size
    if body.image is not None and not _IMAGE_DATA_URI.fullmatch(body.image):
        raise ApiError(400, "invalid_image", "Faqat PNG, JPEG yoki WebP rasm.", en="Only a PNG, JPEG or WebP image.")
    if body.image:
        payload["image"] = [body.image]
    return payload


@router.post("/images")
async def create_image(body: ImageIn, request: Request, user=Depends(require_user)):
    payload = await _image_payload(body, request.app.state.db)
    await _as_playground(request, user)
    return await image_jobs.render(request, payload, user["id"])


@router.post("/images/jobs", status_code=202)
async def create_image_job(body: ImageJobIn, request: Request, user=Depends(require_user)):
    state = request.app.state
    payload = await _image_payload(body, state.db)
    key_id = await run_in_threadpool(playground_key, state.db, user["id"])
    job = await run_in_threadpool(image_jobs.enqueue, state.db, user["id"], key_id, payload,
                                  str(body.operation_id or uuid.uuid4()), client_ip(request))
    state.image_wakeup.set()
    return await run_in_threadpool(image_jobs.get, state.db, user["id"], job)


@router.get("/images/jobs")
def image_job_list(request: Request, user=Depends(require_user)):
    return {"items": image_jobs.listing(request.app.state.db, user["id"])}


@router.get("/images/jobs/{job_id}")
def image_job_status(job_id: str, request: Request, user=Depends(require_user)):
    job = image_jobs.get(request.app.state.db, user["id"], job_id)
    if job is None:
        raise ApiError(404, "image_job_not_found", "Rasm vazifasi topilmadi.", en="Image job not found.")
    return job


@router.delete("/images/jobs/{job_id}")
def dismiss_image_job(job_id: str, request: Request, user=Depends(require_user)):
    if not image_jobs.dismiss(request.app.state.db, user["id"], job_id):
        raise ApiError(404, "image_job_not_found", "Rasm vazifasi topilmadi.", en="Image job not found.")
    return {"ok": True}


# --- activity (2026-12-05): what renders now and what just finished, for the console's alerts ---------------
ACTIVITY_WINDOW = 3600


@router.get("/activity")
def media_activity(request: Request, since: int = 0, user=Depends(require_user)):
    """The user's Playground pictures and clips still rendering, and those finished after `since`
    (at most an hour back), with the usual render time of each one still running."""
    t = now()
    after = max(int(since or 0), t - ACTIVITY_WINDOW)
    return {"now": t, "items": playground_media.activity(request.app.state.db, user["id"], after)}


# --- history (2026-12-03): the account's Playground pictures and clips, on every device ----------------------
@router.get("/media")
async def media_list(request: Request, user=Depends(require_user)):
    items = await run_in_threadpool(playground_media.list_items, request.app.state.db, user["id"])
    return {"items": items, "keep": playground_media.KEEP}


@router.get("/media/{media_id}/content")
async def media_content(media_id: str, request: Request, user=Depends(require_user)):
    row = None
    if playground_media.valid_id(media_id):
        row = await run_in_threadpool(playground_media.content, request.app.state.db, user["id"], media_id)
    if row is None:
        raise ApiError(404, "media_not_found", "Fayl topilmadi.", en="No such file.")
    # Private to the account; the bytes never change, so the browser may keep them
    return Response(bytes(row["data"]), media_type=row["mime"],
                    headers={"Cache-Control": "private, max-age=86400, immutable", "X-Content-Type-Options": "nosniff"})


@router.delete("/media/{media_id}")
async def media_delete(media_id: str, request: Request, user=Depends(require_user)):
    ok = playground_media.valid_id(media_id) and await run_in_threadpool(
        playground_media.delete, request.app.state.db, user["id"], media_id)
    if not ok:
        raise ApiError(404, "media_not_found", "Fayl topilmadi.", en="No such file.")
    return {"ok": True}
