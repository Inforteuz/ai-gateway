"""A picture model on a free daily allowance (owner's call 2026-12-24).

An open model (FLUX.2 klein 4B) on Cloudflare Workers AI, on the owner's own account. By its documentation:
  * 10,000 neurons a day are free, back at 00:00 UTC, no card; a picture costs 104 per megapixel, so about
    60 (1792x1024) to 95 (1024x1024) pictures a day; past that a free account is refused, never billed;
  * the description and the picture are not kept or trained on.

Both settings (`image_free_account`, `image_free_key`) are entered in the admin settings; the key is never
returned. The model is in the catalog only while they are set (sync(), called when they are saved).
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import re
import time

import httpx

from . import catalog
from .common import ApiError
from .db import Database

log = logging.getLogger("gateway.image_free")

API = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/black-forest-labs/{model}"
ACCOUNT = re.compile(r"[0-9a-f]{32}")
TIMEOUT = 60.0
MAX_BYTES = 32 * 1024 * 1024
USED_UP, BUSY = 3036, 3040          # the source's own codes, both sent with 429
_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"RIFF")

# Refusals after which another source may draw the picture (gateway._stand_in_for): none is about the description
SPENT = frozenset({"daily_limit", "rate_limited"})

_rest: tuple[str, float] = ("", 0.0)      # (key, until): the day's allowance of this key is used up


def _credentials(settings: dict) -> tuple[str, str] | None:
    account = (settings.get("image_free_account") or "").strip().lower()
    key = (settings.get("image_free_key") or "").strip()
    return (account, key) if ACCOUNT.fullmatch(account) and key else None


def ready(settings: dict) -> bool:
    return _credentials(settings) is not None


def is_model(model) -> bool:
    return model["provider"] == "external" and model["upstream_name"] == catalog.FREE_IMAGE_UPSTREAM


def sync(db: Database) -> None:
    """The model is offered exactly while it can draw."""
    listed = 1 if ready(db.get_settings()) else 0
    with db.tx() as c:
        c.execute("UPDATE models SET listed=? WHERE provider='external' AND upstream_name=? AND listed<>?",
                  (listed, catalog.FREE_IMAGE_UPSTREAM, listed))


def _next_day(t: float) -> float:
    return (int(t) // 86400 + 1) * 86400 + 60


def _used_up() -> ApiError:
    # 429, not 5xx: nothing is broken, so the model is not switched off as failing (app/model_gate.py)
    wait = max(60, int(_rest[1] - time.time()))
    return ApiError(429, "daily_limit", "Bu modelning bugungi rasmlari tugadi. Ertaga qayta urinib ko'ring.", "rate_limit_error",
                    headers={"Retry-After": str(wait)}, en="Today's pictures of this model are used up. Try again tomorrow.")


def _failure(resp: httpx.Response, key: str) -> ApiError:
    global _rest
    try:
        errors = resp.json().get("errors") or []
        code = next((e.get("code") for e in errors if isinstance(e, dict)), None)
        text = " ".join(str(e.get("message") or "") for e in errors if isinstance(e, dict))
    except (ValueError, AttributeError):
        code, text = None, ""
    log.warning("free pictures refused status=%s code=%s", resp.status_code, code)
    if code == USED_UP or (resp.status_code == 429 and "daily free allocation" in text):
        _rest = (key, _next_day(time.time()))
        return _used_up()
    if resp.status_code == 429:
        return ApiError(429, "rate_limited", "Model hozir band. Birozdan keyin qayta urinib ko'ring.", "rate_limit_error",
                        headers={"Retry-After": "20"}, en="The model is busy right now. Try again shortly.")
    if resp.status_code == 400 and re.search(r"nsfw|flagged|safety|moderat", text, re.I):
        return ApiError(400, "content_refused", "Model bu tavsif bo'yicha rasm chizishni rad etdi.",
                        en="The model refused to draw this description.")
    if resp.status_code in (401, 403):
        return ApiError(503, "model_unavailable", "Bu model hozircha mavjud emas.", "server_error",
                        en="The requested model is unavailable right now.")
    return ApiError(502, "upstream_failed", "Model rasm qaytarmadi. Qayta urinib ko'ring.", "server_error",
                    en="The model returned no picture. Try again.")


async def _one(client: httpx.AsyncClient, account: str, key: str, model: str, prompt: str, width: int, height: int) -> str:
    # The source takes only multipart form data, even without a picture in the request
    form = {"prompt": (None, prompt), "width": (None, str(width)), "height": (None, str(height))}
    try:
        resp = await client.post(API.format(account=account, model=model), files=form,
                                 headers={"Authorization": f"Bearer {key}"}, timeout=httpx.Timeout(TIMEOUT, connect=10.0))
    except httpx.TimeoutException:
        raise ApiError(504, "upstream_timeout", "Model vaqtida javob bermadi.", "server_error",
                       en="The model did not answer in time.") from None
    except httpx.HTTPError:
        raise ApiError(503, "model_offline", "Model hozir ishlamayapti.", "server_error",
                       en="The requested model is offline.") from None
    if resp.status_code != 200:
        raise _failure(resp, key)
    try:
        picture = resp.json()["result"]["image"]
        data = base64.b64decode(picture, validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error):
        picture, data = "", b""
    if not data.startswith(_MAGIC) or len(data) > MAX_BYTES:
        raise ApiError(502, "upstream_failed", "Model rasm qaytarmadi. Qayta urinib ko'ring.", "server_error",
                       en="The model returned no picture. Try again.")
    return picture


async def generate(client: httpx.AsyncClient, settings: dict, upstream: str, prompt: str, size: str, n: int) -> dict:
    """An OpenAI images response. `size` is the native form of ext_media.image_size ("1024*1024").
    Of several pictures, the ones that were drawn are returned (and billed); none drawn is the first error."""
    credentials = _credentials(settings)
    if credentials is None:
        raise ApiError(503, "model_unavailable", "Bu model hozircha mavjud emas.", "server_error",
                       en="The requested model is unavailable right now.")
    account, key = credentials
    if _rest[0] == key and time.time() < _rest[1]:
        raise _used_up()
    width, height = (int(v) for v in size.split("*"))
    results = await asyncio.gather(*(_one(client, account, key, upstream, prompt, width, height) for _ in range(n)),
                                   return_exceptions=True)
    drawn = [r for r in results if isinstance(r, str)]
    if not drawn:
        raise next(r for r in results if isinstance(r, BaseException))
    return {"created": int(time.time()), "data": [{"b64_json": r} for r in drawn]}
