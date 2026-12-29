"""Clips from the model behind OR, on the owner's own subscription.

Owner's call 2026-12-29. Asked first until `omni_media_first_until`; from that day on after the cluster
could not draw a clip and before any other reserve (app/videos.py). Measured that day through OR's /videos/generations:
  * 6 s at 480p in 18-24 s, 10 s at 720p in 109 s; 24 fps with sound, no visible mark;
  * a first picture is taken inline (`image_url`, a data URI);
  * 720p is the most this route draws: 1080p is refused.
OR sends the clip to the first of its accounts, and only one of them has the subscription: the others
answer 403 at once. The file is handed on as it was downloaded.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlsplit

import httpx

from . import ext_media
from .common import ApiError

log = logging.getLogger("videos.omni")

TIMEOUT = 280.0                 # drawing; the source is asked to stop waiting then
FIRST_TIMEOUT = 200.0           # the same while it is asked first: the usual source still has to draw after it
MAX_SECONDS = 15                # the model's own limit
FAILED_REST = 300.0             # after a failure of the source itself: the next clips do not wait for it too
REFUSED_REST = 1800.0           # no subscription, or its allowance is used up
HOSTS = (".x.ai", ".grok.com")  # where the source keeps its files: the address comes from its answer
SHAPES = {"16:9": "1280x720", "9:16": "720x1280"}
_CONTENT = re.compile(r"moderat|content polic|safety|guideline|not allowed|inappropriate", re.I)

_rest_until = 0.0


class Refused(Exception):
    """The description was refused: it is not taken to another source."""


class Late(Exception):
    """No clip in the time given; it may still be drawn there."""


def model(settings: dict) -> str:
    return (settings.get("omni_video_model") or "").strip()


def ready(settings: dict) -> bool:
    return bool(model(settings) and (settings.get("omni_base_url") or "").strip()
                and (settings.get("omni_api_key") or "").strip()) and time.time() >= _rest_until


def _pause(seconds: float, why: str) -> None:
    global _rest_until
    _rest_until = time.time() + seconds
    log.warning("video backup: %s; resting %d s", why, seconds)


def _message(resp: httpx.Response) -> str:
    try:
        error = resp.json()["error"]
        return str(error.get("message") or "") if isinstance(error, dict) else str(error)
    except (ValueError, KeyError, TypeError):
        return ""


async def _file(resp: httpx.Response) -> bytes:
    try:
        url = resp.json()["data"][0]["url"]
        host = urlsplit(url).hostname or ""
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return b""
    if not host.endswith(HOSTS):
        log.warning("video backup: unexpected address of the clip")
        return b""
    clip = await ext_media._download(url)
    return clip if clip[4:8] == b"ftyp" else b""


async def render(client: httpx.AsyncClient, settings: dict, *, prompt: str, size: str, seconds: int,
                 image: str | None, timeout: float = TIMEOUT) -> dict | None:
    """finish_job() arguments for a finished clip; None when another source may be asked."""
    if not ready(settings):
        return None
    width, _, height = size.partition("x")
    portrait = width.isdigit() and height.isdigit() and int(height) > int(width)
    shape = "9:16" if portrait else "16:9"
    seconds = max(1, min(MAX_SECONDS, seconds))
    body = {"model": model(settings), "prompt": prompt, "duration": seconds, "aspect_ratio": shape,
            "resolution": "720p", "timeout_ms": int(timeout * 1000), "max_polls": 120}
    if image:
        body["image_url"] = image
    t0 = time.monotonic()
    try:
        resp = await client.post(settings["omni_base_url"].rstrip("/") + "/videos/generations", json=body,
                                 headers={"Authorization": f"Bearer {settings['omni_api_key']}"},
                                 timeout=httpx.Timeout(timeout + 20, connect=10.0))
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        _pause(FAILED_REST, type(e).__name__)
        return None
    except httpx.TimeoutException:
        _pause(FAILED_REST, "no answer in time")
        raise Late from None
    except httpx.HTTPError as e:
        _pause(FAILED_REST, type(e).__name__)
        return None
    if resp.status_code != 200:
        said = _message(resp)
        if resp.status_code == 504:
            _pause(FAILED_REST, "the clip was not finished in time")
            raise Late
        if _CONTENT.search(said):
            log.info("video backup: the description was refused")
            raise Refused
        if resp.status_code in (400, 422):
            log.warning("video backup: HTTP %s, this clip only", resp.status_code)
            return None
        _pause(REFUSED_REST if resp.status_code in (401, 402, 403, 429) else FAILED_REST, f"HTTP {resp.status_code}")
        return None
    try:
        clip = await _file(resp)
    except ApiError as e:
        log.warning("video backup: the clip was not saved: %s", e.code)
        clip = b""
    if not clip:
        _pause(FAILED_REST, "no clip in the answer")
        return None
    log.info("video backup: %d bytes in %.0f s", len(clip), time.monotonic() - t0)
    return {"status_code": 200, "clip": clip, "mime": "video/mp4", "seconds": str(seconds), "size": SHAPES[shape]}
