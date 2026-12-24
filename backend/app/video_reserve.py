"""A last reserve for clips: a public demo of an open video model, on the owner's own free account.

Owner's call 2026-12-23. Asked only after the cluster could not draw a clip (app/videos.py), and only while
the key is set (setting `video_reserve_key`, entered in the admin settings, never returned). Measured that day:
  * 5 s, 1536x1024, 24 fps with sound in 107 s, no watermark; the model's license is free for small companies
    and claims nothing on the output;
  * a clip used 32 s of the account's daily GPU time, but 112 s must be left to start one, so a free
    account (300 s a day) gives about six clips;
  * a used-up day is told only in the event stream ("exceeded your ZeroGPU quota ... Try again in 23:56:18").

The description and the picture go to somebody else's public server, so this is never the first choice.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
import uuid

import httpx

log = logging.getLogger("videos.reserve")

HOST = "https://lightricks-ltx-2-3.hf.space"
FUNCTION = "generate_video"
TIMEOUT = 300.0                 # waiting in the queue and drawing
MAX_SECONDS = 10                # the demo's own limit
MAX_BYTES = 64 * 1024 * 1024
FPS = 24
FAILED_REST = 300.0             # after a failure of the demo itself: the next clips do not wait for it too
_LEFT = re.compile(r"try again in (?:(\d+) days?, )?(\d+):(\d\d):(\d\d)", re.I)

_lock = asyncio.Lock()          # one clip at a time: each needs most of the day's time to be left
_rest: tuple[str, float] = ("", 0.0)     # (key, until): a new key is asked at once, in every process


class ReserveError(RuntimeError):
    """No clip; `rest` is how long the reserve is not asked again."""

    def __init__(self, message: str, rest: float = FAILED_REST):
        super().__init__(message)
        self.rest = rest


def valid_key(key) -> bool:
    """Only this source's own keys: another service's key entered here by mistake must not be sent to it."""
    return bool(re.fullmatch(r"hf_[A-Za-z0-9]{8,}", (key or "").strip()))


def _key(settings: dict) -> str:
    key = (settings.get("video_reserve_key") or "").strip()
    return key if valid_key(key) else ""


def ready(settings: dict) -> bool:
    key = _key(settings)
    return bool(key) and not (_rest[0] == key and time.time() < _rest[1])


def shape(size: str) -> tuple[int, int]:
    """Width and height the model takes (multiples of 64), nearest to the 16:9 / 9:16 clips of the main model."""
    try:
        w, h = (int(v) for v in size.split("x"))
    except ValueError:
        w, h = 16, 9
    return (704, 1280) if h > w else (1280, 704)


def refusal(output) -> ReserveError:
    text = str((output or {}).get("error") or "") if isinstance(output, dict) else ""
    if "quota" in text.lower():
        m = _LEFT.search(text)
        d, h, mi, s = (int(v or 0) for v in m.groups()) if m else (0, 6, 0, 0)
        # With a working key the source does not advise to sign in
        why = "the key was not accepted" if "authenticate" in text.lower() else "today's time is used up"
        return ReserveError(why, d * 86400 + h * 3600 + mi * 60 + s + 60)
    return ReserveError(f"the source failed: {text[:160] or 'no reason given'}")


async def _upload(client: httpx.AsyncClient, headers: dict, image: str) -> dict:
    head, _, data = image.partition(",")
    mime = head[5:].split(";")[0].lower()
    name = f"frame.{mime.rpartition('/')[2]}"
    resp = await client.post(f"{HOST}/gradio_api/upload", headers=headers, timeout=60.0,
                             files={"files": (name, base64.b64decode(data), mime)})
    if resp.status_code != 200:
        raise ReserveError(f"the picture was not taken: HTTP {resp.status_code}")
    return {"path": resp.json()[0], "orig_name": name, "mime_type": mime, "meta": {"_type": "gradio.FileData"}}


async def _function_index(client: httpx.AsyncClient, headers: dict) -> int:
    resp = await client.get(f"{HOST}/config", headers=headers, timeout=30.0)
    for d in resp.json()["dependencies"] if resp.status_code == 200 else ():
        if d.get("api_name") == FUNCTION:
            return d["id"]
    raise ReserveError(f"the source is not running: HTTP {resp.status_code}")


async def _file(client: httpx.AsyncClient, headers: dict, url) -> bytes:
    # Only from the same server: the address comes from its answer
    if not isinstance(url, str) or not url.startswith(f"{HOST}/gradio_api/file="):
        raise ReserveError("unexpected address of the clip")
    data = bytearray()
    async with client.stream("GET", url, headers=headers, timeout=60.0) as resp:
        if resp.status_code != 200:
            raise ReserveError(f"the clip was not saved: HTTP {resp.status_code}")
        async for chunk in resp.aiter_bytes():
            data += chunk
            if len(data) > MAX_BYTES:
                raise ReserveError("the clip is too large")
    if data[4:8] != b"ftyp":
        raise ReserveError("unexpected clip format")
    return bytes(data)


async def _draw(client: httpx.AsyncClient, key: str, prompt: str, width: int, height: int, seconds: int,
                image: str | None) -> bytes:
    headers = {"x-hf-authorization": f"Bearer {key}"}       # as the source's own Python client sends it
    index = await _function_index(client, headers)
    frame = await _upload(client, headers, image) if image else None
    session = uuid.uuid4().hex[:12]
    # picture, description, seconds, rewrite the description, seed, random seed, height, width
    resp = await client.post(f"{HOST}/gradio_api/queue/join", headers=headers, timeout=30.0, json={
        "data": [frame, prompt, seconds, False, 0, True, height, width], "fn_index": index, "session_hash": session})
    if resp.status_code != 200:
        raise ReserveError(f"the clip was not started: HTTP {resp.status_code}")
    async with client.stream("GET", f"{HOST}/gradio_api/queue/data", params={"session_hash": session}, headers=headers,
                             timeout=httpx.Timeout(60.0, connect=10.0)) as events:
        async for line in events.aiter_lines():
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:])
            if event.get("msg") != "process_completed":
                continue
            output = event.get("output")
            if not event.get("success") or not isinstance(output, dict) or not (output.get("data") or [None])[0]:
                raise refusal(output)
            clip = output["data"][0]
            clip = clip.get("video") or clip
            break
        else:
            raise ReserveError("the source closed the connection")
    return await _file(client, headers, clip.get("url"))


async def render(client: httpx.AsyncClient, settings: dict, *, prompt: str, size: str, seconds: int,
                 image: str | None) -> dict | None:
    """finish_job() arguments for a finished clip, or None: the caller then reports the main model's own failure."""
    global _rest
    if not ready(settings):
        return None
    async with _lock:
        if not ready(settings):         # the clip before this one used up the day
            return None
        width, height = shape(size)
        seconds = max(1, min(MAX_SECONDS, seconds))
        t0 = time.monotonic()
        try:
            clip = await asyncio.wait_for(_draw(client, _key(settings), prompt, width, height,
                                                seconds, image), TIMEOUT)
        except ReserveError as e:
            _rest = (_key(settings), time.time() + e.rest)
            log.warning("video reserve: %s; resting %d s", e, e.rest)
            return None
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            _rest = (_key(settings), time.time() + FAILED_REST)
            log.warning("video reserve: %s; resting %d s", type(e).__name__, FAILED_REST)
            return None
    log.info("video reserve: %d bytes in %.0f s", len(clip), time.monotonic() - t0)
    return {"status_code": 200, "clip": clip, "mime": "video/mp4", "seconds": str(seconds), "size": f"{width}x{height}"}
