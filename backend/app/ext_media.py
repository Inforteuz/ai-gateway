"""Pictures and clips from the external source's native media API (owner's call 2026-11-29).

The external source (provider "external", settings `external_base_url` / `external_api_key`)
speaks OpenAI for chat, but its picture and clip models answer only on its own native routes:

- pictures: POST {host}/api/v1/services/aigc/multimodal-generation/generation (synchronous);
- clips:    POST {host}/api/v1/services/aigc/video-generation/video-synthesis with
            `X-DashScope-Async: enable`, then GET {host}/api/v1/tasks/{task_id} until it ends.

Every request asks for no watermark: some models stamp their own brand name in a corner by
default (seen on a clip on 2026-11-30), and the client must not see where the file was made.

Both return links to the source's own file storage that expire within a day. The gateway
downloads the file and hands the client the bytes (pictures as `b64_json`, clips through the
/v1/videos job store), so the client never sees where the file was made.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import math
import re
import time
from urllib.parse import urlsplit

import httpx
from fastapi.concurrency import run_in_threadpool

from cluster.attachments import AttachmentError, _fetch_public

from . import catalog
from .common import ApiError

log = logging.getLogger("gateway.ext_media")

IMAGE_UPSTREAMS = catalog.EXT_IMAGE_UPSTREAMS
VIDEO_UPSTREAMS = frozenset({"wan3.0-video", "happyhorse-1.1-t2v", "happyhorse-1.1-i2v", "happyhorse-1.1-r2v"})
# Clip models that start from the client's picture (`input_reference` on /v1/videos), as the
# native `input.media` item they need: i2v animates it as the first frame, r2v keeps its subject
# as a reference. Both refuse a request without it. Checked live on 2026-11-30.
VIDEO_MEDIA = {"happyhorse-1.1-i2v": "first_frame", "happyhorse-1.1-r2v": "reference_image"}

IMAGE_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
VIDEO_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
TASK_PATH = "/api/v1/tasks/"

IMAGE_TIMEOUT = 150.0       # the slowest picture model takes about a minute
CONNECT_RETRY_PAUSE = 1.0   # before the one retry of a request that never connected
VIDEO_TIMEOUT = 600.0       # a 5 s clip renders in one to three minutes
POLL_EVERY = 5.0
MAX_IMAGES = 4
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_IMAGE_TOTAL_BYTES = 64 * 1024 * 1024
# OpenAI-style sizes (the playground's formats), mapped to the native form; checked live
# on 2026-11-29 with square, 3:2, 3:4 and 16:9 pictures.
IMAGE_SIZES = {v: v.replace("x", "*") for v in (
    "1024x1024", "1536x1024", "1024x1536", "1792x1024", "1024x1792", "1536x1152", "1152x1536")}
DEFAULT_IMAGE_SIZE = "1024x1024"
# Clip shapes: OpenAI size -> native aspect ratio; length is fixed at 5 s, 720p.
VIDEO_RATIOS = {"1280x720": "16:9", "720x1280": "9:16"}
VIDEO_SECONDS = "5"


def is_image_model(model) -> bool:
    return model["provider"] == "external" and model["upstream_name"] in IMAGE_UPSTREAMS


def is_video_model(model) -> bool:
    return model["provider"] == "external" and model["upstream_name"] in VIDEO_UPSTREAMS


def video_image(upstream: str) -> str | None:
    """The `input.media` type a clip model needs the client's picture as; None if it takes none."""
    return VIDEO_MEDIA.get(upstream)


def _host(settings: dict) -> str:
    base = (settings.get("external_base_url") or "").strip()
    parts = urlsplit(base)
    if not parts.scheme or not parts.netloc:
        raise ApiError(503, "model_unavailable", "Bu model hozircha mavjud emas.", "server_error",
                       en="The requested model is unavailable right now.")
    return f"{parts.scheme}://{parts.netloc}"


def _headers(settings: dict, extra: dict | None = None) -> dict:
    return {"Authorization": f"Bearer {settings.get('external_api_key') or ''}",
            "Content-Type": "application/json", **(extra or {})}


def _backup(settings: dict) -> dict | None:
    """The second account (`external_backup_*`) as settings of its own, or None when not set.
    2026-12-07: a second account of the same source was bought for pictures and clips."""
    base = (settings.get("external_backup_base_url") or "").strip()
    key = (settings.get("external_backup_api_key") or "").strip()
    parts = urlsplit(base)
    if not key or not parts.scheme or not parts.netloc:
        return None
    return {**settings, "external_base_url": base, "external_api_key": key}


def _try_backup(exc: ApiError) -> bool:
    """A refusal that belongs to the account (quota, auth, overload, server error), not the request:
    the second account is asked. A content refusal (400) or a face refusal is the client's answer, and
    a timeout is not repeated: the client has already waited the full time once."""
    return exc.status >= 500 and exc.code != "upstream_timeout"


def image_size(value) -> str:
    if value in (None, ""):
        return IMAGE_SIZES[DEFAULT_IMAGE_SIZE]
    if not isinstance(value, str) or value.strip() not in IMAGE_SIZES:
        sizes = ", ".join(IMAGE_SIZES)
        raise ApiError(400, "invalid_size", f"Bu model uchun 'size': {sizes}.",
                       en=f"`size` for this model must be one of: {sizes}.")
    return IMAGE_SIZES[value.strip()]


def nearest_size(value) -> str:
    """The offered size closest in shape to what another model was asked for (a stand-in must not refuse it)."""
    m = re.fullmatch(r"\s*(\d{1,5})\s*[x:*]\s*(\d{1,5})\s*", value) if isinstance(value, str) else None
    if not m or not int(m[1]) or not int(m[2]):
        return DEFAULT_IMAGE_SIZE

    def shape(w, h):
        return math.log(int(w) / int(h))
    return min(IMAGE_SIZES, key=lambda s: abs(shape(*s.split("x")) - shape(m[1], m[2])))


def image_count(value) -> int:
    if value in (None, ""):
        return 1
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_IMAGES:
        raise ApiError(400, "invalid_n", f"'n' 1 dan {MAX_IMAGES} gacha bo'lishi kerak.",
                       en=f"`n` must be from 1 to {MAX_IMAGES}.")
    return value


# The source's refusal codes for a picture of a real person (checked live on 2026-12-02 with a
# public figure's name): the client is told why, since rephrasing the same subject cannot help.
FACE_CODES = frozenset({"FaceDetectionSuspect"})


def _upstream_code(resp: httpx.Response) -> str:
    try:
        code = resp.json().get("code")
    except (ValueError, AttributeError):
        return ""
    return code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", code) else ""


def plan_refused(resp: httpx.Response) -> bool:
    """The account cannot pay (credits used up, plan expired, key gone), as opposed to a short burst limit.
    The source's codes (seen live 2026-12-23 with "1-month quota has been exhausted"): 429 insufficient_quota / Throttling.AllocationQuota for a used-up plan,
    Throttling and Throttling.RateQuota for a burst; 401/403 when the key or the plan is no longer valid."""
    code = _upstream_code(resp) or _openai_code(resp)
    if resp.status_code in (401, 402, 403):
        return code not in FACE_CODES
    return ((resp.status_code == 429 and ("insufficient_quota" in code or "AllocationQuota" in code))
            or code == "Arrearage")


def _openai_code(resp: httpx.Response) -> str:
    try:
        code = resp.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return ""
    return code if isinstance(code, str) else ""


def _refusal(resp: httpx.Response, code: str) -> ApiError:
    if plan_refused(resp):
        exc = ApiError(503, "model_unavailable", "Bu model hozircha mavjud emas.", "server_error",
                       en="The requested model is unavailable right now.")
        exc.plan_out = True
        return exc
    return _upstream_failure(resp.status_code, f"HTTP {resp.status_code}", code)


def plan_out(exc: ApiError) -> bool:
    """Every account refused for want of credits: app/media_plan.py takes the model off the catalog."""
    return bool(getattr(exc, "plan_out", False))


def _both(first: ApiError, second: ApiError) -> ApiError:
    """The second account's refusal is final; the plan is out only when the first one cannot pay either.
    A connection the source cut counts as "cannot": a dead key is refused while a large picture is still
    being sent, which looks like `model_offline` (2026-12-23, every image-to-video clip of the evening)."""
    if plan_out(second) and not plan_out(first) and first.code != "model_offline":
        second.plan_out = False
    return second


def _upstream_failure(status: int, label: str, code: str = "") -> ApiError:
    """Maps the source's status to the gateway's retryable/final errors, without its own text."""
    if code in FACE_CODES:
        return ApiError(400, "face_rejected",
                        "Model haqiqiy odamlar, jumladan taniqli shaxslar rasmini chizmaydi. Tavsifni o'zgartiring.",
                        en="The model does not draw real people, including public figures. Change the prompt.")
    if status == 429:
        return ApiError(503, "model_busy", "Model band. Birozdan keyin qayta urinib ko'ring.", "server_error",
                        {"Retry-After": "10"})
    if status in (400, 422):
        # Mostly the source's content filter: the prompt is the client's to change.
        return ApiError(400, "upstream_rejected", "Model so'rovni rad etdi. So'rovni o'zgartirib ko'ring.",
                        en="The model rejected the request. Try rephrasing the prompt.")
    return ApiError(502, "upstream_failed", f"Model javob bermadi ({label}).", "server_error",
                    en="The model did not return an answer.")


async def _download(url: str, *, limit: int = MAX_FILE_BYTES) -> bytes:
    if limit <= 0:
        raise ApiError(502, "upstream_failed", "Model fayli juda katta.", "server_error",
                       en="The model's file is too large.")
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            raise ValueError
        data, _ = await run_in_threadpool(_fetch_public, url, limit, 60.0)
    except (AttachmentError, ValueError):
        raise ApiError(502, "upstream_failed", "Model fayli yuklab olinmadi.", "server_error",
                       en="The model's file could not be fetched.") from None
    if len(data) > limit:
        raise ApiError(502, "upstream_failed", "Model fayli juda katta.", "server_error",
                       en="The model's file is too large.")
    return data


async def generate_image(client: httpx.AsyncClient, settings: dict, upstream: str, prompt: str,
                         size: str, n: int) -> dict:
    """One synchronous picture request. Returns an OpenAI images response with `b64_json` items.
    When the first account refuses for its own reasons, the second one (`external_backup_*`) draws it."""
    try:
        return await _generate_image(client, settings, upstream, prompt, size, n)
    except ApiError as exc:
        backup = _backup(settings)
        if backup is None or not _try_backup(exc):
            raise
        log.warning("external media: picture goes to the second account after %s", exc.code)
        try:
            return await _generate_image(client, backup, upstream, prompt, size, n)
        except ApiError as second:
            raise _both(exc, second)


async def _generate_image(client: httpx.AsyncClient, settings: dict, upstream: str, prompt: str,
                          size: str, n: int) -> dict:
    body = {"model": upstream,
            "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
            "parameters": {"size": size, "n": n, "watermark": False}}
    try:
        try:
            resp = await client.post(_host(settings) + IMAGE_PATH, json=body, headers=_headers(settings),
                                     timeout=httpx.Timeout(IMAGE_TIMEOUT, connect=10.0))
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # Nothing reached the source, so a second try cannot draw (or bill) twice. The office
            # link's resolver drops a lookup now and then: a picture failed after 10 s on 2026-12-02.
            await asyncio.sleep(CONNECT_RETRY_PAUSE)
            resp = await client.post(_host(settings) + IMAGE_PATH, json=body, headers=_headers(settings),
                                     timeout=httpx.Timeout(IMAGE_TIMEOUT, connect=10.0))
    except httpx.TimeoutException:
        raise ApiError(504, "upstream_timeout", "Model vaqtida javob bermadi.", "server_error",
                       en="The model did not answer in time.")
    except httpx.HTTPError:
        raise ApiError(503, "model_offline", "Model hozir ishlamayapti.", "server_error",
                       en="The requested model is offline.")
    if resp.status_code != 200:
        code = _upstream_code(resp)
        log.warning("external media refused status=%s code=%s", resp.status_code, code or "-")
        raise _refusal(resp, code)
    try:
        choices = resp.json()["output"]["choices"]
        urls = [part["image"] for ch in choices for part in ch["message"]["content"]
                if isinstance(part, dict) and isinstance(part.get("image"), str)]
    except (ValueError, KeyError, TypeError):
        urls = []
    pictures = []
    remaining = MAX_IMAGE_TOTAL_BYTES
    for url in urls[:n]:
        image = await _download(url, limit=min(remaining, MAX_FILE_BYTES))
        remaining -= len(image)
        pictures.append({"b64_json": base64.b64encode(image).decode()})
    # An empty list is billed as nothing: gateway._respond_json fails it as "no_image".
    return {"created": int(time.time()), "data": pictures}


async def render_video(client: httpx.AsyncClient, settings: dict, upstream: str, prompt: str,
                       size: str, image: str | None = None) -> bytes:
    """Starts a clip task, waits for it and returns the mp4 bytes. Raises ApiError on failure.

    `image` is the client's picture as a data URI (videos.check_image); the source takes it inline,
    so no address of ours is handed out. It is sent only to a model in VIDEO_MEDIA.
    """
    ratio = VIDEO_RATIOS.get(size, VIDEO_RATIOS["1280x720"])
    host = _host(settings)
    media_type = video_image(upstream)
    if media_type and not image:
        raise ApiError(400, "image_required", "Bu model uchun 'input_reference' rasm kerak.",
                       en="This model needs a picture in `input_reference`.")
    body = {"model": upstream, "input": {"prompt": prompt},
            "parameters": {"resolution": "720P", "duration": int(VIDEO_SECONDS), "ratio": ratio, "watermark": False}}
    if media_type:
        body["input"]["media"] = [{"type": media_type, "url": image}]

    async def start(account: dict) -> httpx.Response:
        try:
            resp = await client.post(_host(account) + VIDEO_PATH, json=body,
                                     headers=_headers(account, {"X-DashScope-Async": "enable"}),
                                     timeout=httpx.Timeout(60.0, connect=10.0))
        except httpx.ReadTimeout:
            # The request went out and no answer came: the source may have made the task anyway.
            # Not repeated on the second account, which could start (and charge) the same clip twice.
            # 2026-12-10: an image-to-video clip waited 60 s on each account and still got no video.
            log.warning("external media: no answer to the clip start in 60 s")
            raise ApiError(504, "upstream_timeout", "Model vaqtida javob bermadi.", "server_error",
                           en="The video model did not answer in time.")
        except httpx.HTTPError:
            raise ApiError(503, "model_offline", "Model hozir ishlamayapti.", "server_error",
                           en="The video model is offline.")
        if resp.status_code != 200:
            code = _upstream_code(resp)
            log.warning("external media refused status=%s code=%s", resp.status_code, code or "-")
            raise _refusal(resp, code)
        return resp

    try:
        resp = await start(settings)
    except ApiError as exc:
        # The clip is started on the second account when the first refuses for its own reasons
        # (quota, auth, overload); the task is then polled on the account that runs it.
        backup = _backup(settings)
        if backup is None or not _try_backup(exc):
            raise
        log.warning("external media: clip goes to the second account after %s", exc.code)
        settings, host = backup, _host(backup)
        try:
            resp = await start(settings)
        except ApiError as second:
            raise _both(exc, second)
    try:
        task_id = resp.json()["output"]["task_id"]
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ApiError(502, "upstream_failed", "Model vazifa yaratmadi.", "server_error",
                       en="The video model did not start the clip.")
    deadline = time.monotonic() + VIDEO_TIMEOUT
    while time.monotonic() < deadline:
        await asyncio.sleep(POLL_EVERY)
        try:
            poll = await client.get(host + TASK_PATH + task_id, headers=_headers(settings),
                                    timeout=httpx.Timeout(30.0, connect=10.0))
            out = poll.json().get("output") or {} if poll.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            continue        # one failed poll is not a failed clip
        status = out.get("task_status")
        if status == "SUCCEEDED" and isinstance(out.get("video_url"), str):
            return await _download(out["video_url"])
        if status in ("FAILED", "CANCELED", "UNKNOWN"):
            raise ApiError(502, "upstream_failed", "Video chiqmadi.", "server_error",
                           en="The video model returned no video.")
    raise ApiError(504, "upstream_timeout", "Video vaqtida tayyor bo'lmadi.", "server_error",
                   en="The video model did not finish in time.")
