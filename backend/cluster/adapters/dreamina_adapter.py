"""Dreamina: a video reserve for the owner's own clips, through the site's official MCP server.

The owner signs in once and approves access (OAuth); the grant lives in one file outside the repository
and is renewed here. Nothing on the site is clicked. Measured 2026-12-23 on a free account:
  - seedance_2.6_flash, 720p, 5 s: 50 credits, drawn in about a minute, 1280x720 with sound;
  - almost every other model asks for a subscription;
  - `quoteOnly` names the price without spending. A plan made that way cannot be submitted afterwards
    (the server refuses its id), so the clip is asked for under an id of its own;
  - the clip carries the site's visible mark on a free account; it is returned as downloaded, mark included;
  - a picture is uploaded to a host this server's network cannot reach, so only text clips are drawn here.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
import uuid
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("cluster.dreamina")

MCP = "https://www.dreamina.com/mcp"
TOKEN = "https://dreamina.capcut.com/oauth/token"
CLIP_HOSTS = (".capcut.com", ".dreamina.com")
MODEL, RESOLUTION, SECONDS = "seedance_2.6_flash", "720p", 5
MAX_COST = 60            # credits: a dearer clip is not the one measured above
MAX_BYTES = 200 * 1024 * 1024
POLL = 6.0
PROTOCOL = "2025-06-18"
CANVAS = "AI Gateway"
# Always the same canvas: creating it again is a no-op on the server
CANVAS_ID = str(uuid.UUID(hashlib.sha256(b"ai-gateway-video-reserve").hexdigest()[:32]))
REFUSED = re.compile(r"moderat|inappropriate|violat|sensitive|content polic|guideline|unsafe|copyright", re.I)
NO_CREDITS = re.compile(r"insufficient|not enough|out of credit|credits? (?:is|are) (?:used|exhausted)|balance", re.I)


class DreaminaError(RuntimeError):
    """code: quota_exceeded | login_required | content_refused | timeout | unavailable"""

    def __init__(self, code: str, message: str, until: Optional[float] = None):
        super().__init__(message)
        self.code, self.until = code, until


def ready(path: str) -> bool:
    return bool(path) and os.path.isfile(path)


def _save(path: str, grant: dict) -> None:
    """The old refresh token stops working once a new one is issued: the file is replaced whole or not at all."""
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(grant, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".new", path)


async def _access_token(client: httpx.AsyncClient, path: str) -> str:
    try:
        with open(path) as f:
            grant = json.load(f)
        if grant["access_token"] and float(grant.get("expires_at") or 0) - time.time() > 600:
            return grant["access_token"]
        form = {"grant_type": "refresh_token", "refresh_token": grant["refresh_token"],
                "client_id": grant["client_id"], "resource": MCP}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise DreaminaError("login_required", f"no usable grant ({type(e).__name__})") from None
    r = await client.post(TOKEN, data=form)
    if r.status_code in (400, 401, 403):
        raise DreaminaError("login_required", f"the grant was not renewed ({r.status_code})")
    if r.status_code != 200:
        raise DreaminaError("unavailable", f"token endpoint answered {r.status_code}")
    new = r.json()
    grant.update(access_token=new["access_token"], refresh_token=new.get("refresh_token") or grant["refresh_token"],
                 expires_at=time.time() + int(new.get("expires_in") or 3600))
    _save(path, grant)
    return grant["access_token"]


class _Session:
    def __init__(self, client: httpx.AsyncClient, token: str):
        self.client, self.n = client, 0
        self.headers = {"authorization": f"Bearer {token}", "accept": "application/json, text/event-stream",
                        "mcp-protocol-version": PROTOCOL}

    async def rpc(self, method: str, params: dict, notify: bool = False) -> dict:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self.n += 1
            body["id"] = self.n
        r = await self.client.post(MCP, json=body, headers=self.headers)
        if r.status_code in (401, 403):
            raise DreaminaError("login_required", f"access refused ({r.status_code})")
        if r.status_code >= 400:
            raise DreaminaError("unavailable", f"{method} answered {r.status_code}")
        if r.headers.get("mcp-session-id"):
            self.headers["mcp-session-id"] = r.headers["mcp-session-id"]
        if notify:
            return {}
        if "text/event-stream" in r.headers.get("content-type", ""):
            events = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:") and line[5:].strip()]
        else:
            events = [r.json()]
        for event in events:
            if event.get("id") == self.n:
                if "error" in event:
                    raise DreaminaError("unavailable", str(event["error"].get("message"))[:200])
                return event.get("result") or {}
        raise DreaminaError("unavailable", f"{method}: no answer")

    async def open(self) -> None:
        await self.rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                      "clientInfo": {"name": "ai-gateway", "version": "1"}})
        await self.rpc("notifications/initialized", {}, notify=True)

    async def tool(self, name: str, /, **arguments: Any) -> dict:
        result = await self.rpc("tools/call", {"name": name, "arguments": arguments})
        answer = result.get("structuredContent")
        if not isinstance(answer, dict):
            text = "".join(c.get("text") or "" for c in result.get("content") or [])
            try:
                answer = json.loads(text)
            except ValueError:
                answer = {"status": "error", "message": text[:200]}
        if result.get("isError") or answer.get("status") == "error":
            raise _failure(answer)
        return answer


def _failure(answer: dict) -> DreaminaError:
    detail = " ".join(str(x) for x in (answer.get("reason"), answer.get("message"),
                                       (answer.get("validation") or {}).get("detail")) if x)[:300] or "no reason given"
    if REFUSED.search(detail):
        return DreaminaError("content_refused", detail)
    if NO_CREDITS.search(detail):
        return DreaminaError("quota_exceeded", detail)
    return DreaminaError("unavailable", detail)


async def _download(client: httpx.AsyncClient, url: str) -> bytes:
    data = bytearray()
    parts = urlsplit(url)
    if parts.scheme != "https" or not (parts.hostname or "").endswith(CLIP_HOSTS):
        raise DreaminaError("unavailable", f"unexpected clip address ({parts.hostname})")
    async with client.stream("GET", url) as r:
        r.raise_for_status()
        async for chunk in r.aiter_bytes():
            data += chunk
            if len(data) > MAX_BYTES:
                raise DreaminaError("unavailable", "the clip is too large")
    if data[4:8] != b"ftyp":
        raise DreaminaError("unavailable", "unexpected clip format")
    return bytes(data)


async def reserve_clip(path: str, prompt: str, *, aspect: str = "16:9", timeout: float = 240.0,
                       transport: Optional[httpx.AsyncBaseTransport] = None) -> tuple[bytes, dict]:
    """One text clip. Asked for once: after it is accepted nothing is sent again, whatever happens."""
    deadline = time.monotonic() + timeout
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=10.0), transport=transport) as client:
            session = _Session(client, await _access_token(client, path))
            await session.open()
            await session.tool("create_canvas", projectId=CANVAS_ID, name=CANVAS)
            ask = {"projectId": CANVAS_ID, "mode": "t2v", "model": MODEL, "prompt": prompt, "ratio": aspect,
                   "durationSeconds": SECONDS, "resolution": RESOLUTION}
            quote = await session.tool("generate_video", clientRequestId=str(uuid.uuid4()), quoteOnly=True, **ask)
            cost = quote.get("quotedCredits")
            if not isinstance(cost, (int, float)) or cost > MAX_COST:
                raise DreaminaError("unavailable", f"a clip costs {cost} credits, more than {MAX_COST}")
            request_id = str(uuid.uuid4())
            sent = await session.tool("generate_video", clientRequestId=request_id, **ask)
            if sent.get("status") != "submitted":
                # Above some price the site wants a person's yes: that is the owner's, not ours
                raise DreaminaError("unavailable", f"not accepted: {sent.get('status')}")
            log.info("dreamina clip accepted credits=%s", sent.get("quotedCredits"))
            return await _result(client, session, request_id, deadline)
    except httpx.HTTPError as e:
        raise DreaminaError("unavailable", type(e).__name__) from None


async def _result(client, session: _Session, request_id: str, deadline: float) -> tuple[bytes, dict]:
    """From here on the credits are spent, so a lost connection or a server fault is retried until the time is up."""
    clip: Optional[dict] = None
    while time.monotonic() < deadline:
        await asyncio.sleep(POLL)
        try:
            if clip is None:
                try:
                    answer = await session.tool("get_operation_statuses", projectId=CANVAS_ID, clientRequestIds=[request_id])
                except DreaminaError as e:
                    if e.code == "login_required":
                        raise
                    log.warning("dreamina: %s while waiting", e)
                    continue
                task = (answer.get("operations") or [{}])[0]
                if task.get("status") in ("failed", "error", "cancelled", "canceled"):
                    raise _failure(task)
                if task.get("status") != "succeeded":
                    continue
                clip = next((r for r in task.get("resources") or [] if r.get("downloadUrl")), None)
                if clip is None:
                    continue
            data = await _download(client, clip["downloadUrl"])
        except httpx.HTTPError as e:
            log.warning("dreamina: %s while waiting", type(e).__name__)
            continue
        return data, {"seconds": clip.get("durationSeconds") or SECONDS,
                      "size": f"{clip.get('width') or 1280}x{clip.get('height') or 720}", "fps": 24}
    raise DreaminaError("timeout", "the clip was not ready in time")
