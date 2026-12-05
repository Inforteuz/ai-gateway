"""Playground history: the pictures and clips a user made in the console Playground.

Stored per account, so the list is the same on every device and survives a cleared browser.
Only console work is recorded (routes_playground.py), never /v1 API requests: those stay a
receipt without the prompt, as before.

- A picture is recorded when the image request succeeds, with its bytes (or the provider's
  link when it sent no bytes) and what it cost.
- A clip is recorded when its job is queued. Its status, error and cost are read from
  video_jobs; when the job finishes, videos.finish_job copies the clip here (`attach_clip`),
  because video_files are purged after a day.
- The newest KEEP rows per user are kept; older ones are deleted on the next insert.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import uuid

from .db import Database, now

log = logging.getLogger("gateway.playground_media")

KEEP = 60
_ID = re.compile(r"(img_[0-9a-f]{24}|video_[0-9a-f]{24})")
_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def valid_id(media_id: str) -> bool:
    return bool(_ID.fullmatch(media_id or ""))


def _trim(c, user_id: int) -> None:
    c.execute(
        """DELETE FROM playground_media WHERE user_id=? AND id NOT IN (
               SELECT id FROM playground_media WHERE user_id=? ORDER BY created_at DESC, id DESC LIMIT ?)""",
        (user_id, user_id, KEEP))


def record_image(db: Database, user_id: int, *, model: str, prompt: str, size: str | None, edited: bool,
                 response_body: bytes, cost: int = 0, media_id: str | None = None,
                 job_id: str | None = None) -> str | None:
    """Saves the picture from a successful image response. None when the body holds no picture."""
    try:
        data = json.loads(response_body)
        pic = (data.get("data") or [None])[0] or {}
    except (ValueError, AttributeError, IndexError):
        return None
    raw, url, mime = None, None, pic.get("mime_type") or "image/png"
    if pic.get("b64_json"):
        try:
            raw = base64.b64decode(pic["b64_json"], validate=True)
        except (binascii.Error, ValueError):
            return None
    elif isinstance(pic.get("url"), str) and pic["url"].startswith(("https://", "data:image/")):
        url = pic["url"]
    else:
        return None
    if mime not in _MIMES:
        mime = "image/png"
    media_id = media_id or "img_" + uuid.uuid4().hex[:24]
    with db.tx() as c:
        if job_id is not None and not c.execute(
                "SELECT 1 FROM playground_image_jobs WHERE id=? AND user_id=? AND status='running'",
                (job_id, user_id)).fetchone():
            return None
        c.execute(
            """INSERT INTO playground_media(id, user_id, kind, model, prompt, size, edited, mime, data, url, cost, created_at)
               VALUES (?,?, 'image', ?,?,?,?,?,?,?,?,?)""",
            (media_id, user_id, model, prompt, size, int(edited), mime if raw else None, raw, url, cost, now()))
        _trim(c, user_id)
    return media_id


def record_video(db: Database, user_id: int, *, job_id: str, model: str, prompt: str, size: str | None,
                 edited: bool) -> None:
    with db.tx() as c:
        c.execute(
            """INSERT INTO playground_media(id, user_id, kind, model, prompt, size, edited, created_at)
               VALUES (?,?, 'video', ?,?,?,?,?) ON CONFLICT (id) DO NOTHING""",
            (job_id, user_id, model, prompt, size, int(edited), now()))
        _trim(c, user_id)


def attach_clip(c, job_id: str, mime: str, clip: bytes) -> None:
    """Called inside videos.finish_job's transaction: keeps a Playground clip past the day
    video_files lives. A no-op for API clips (no row)."""
    c.execute("UPDATE playground_media SET mime=?, data=? WHERE id=? AND kind='video'", (mime, clip, job_id))


def list_items(db: Database, user_id: int) -> list[dict]:
    rows = db.all(
        """SELECT m.id, m.kind, m.model, m.prompt, m.size, m.edited, m.mime, m.url, m.cost, m.created_at,
                  (m.data IS NOT NULL) AS has_data,
                  j.status AS job_status, j.error AS job_error, j.cost AS job_cost, j.created_at AS job_created
           FROM playground_media m LEFT JOIN video_jobs j ON m.kind = 'video' AND j.id = m.id
           WHERE m.user_id=? ORDER BY m.created_at DESC, m.id DESC LIMIT ?""",
        (user_id, KEEP))
    out = []
    for r in rows:
        item = {"id": r["id"], "kind": r["kind"], "model": r["model"], "prompt": r["prompt"], "size": r["size"],
                "edited": bool(r["edited"]), "created_at": r["created_at"]}
        if r["kind"] == "image":
            item.update(status="done", cost=r["cost"], mime=r["mime"] or "image/png",
                        src=r["url"] or (f"/portal/playground/media/{r['id']}/content" if r["has_data"] else None))
        else:
            status = r["job_status"] or "failed"
            item.update(status=status, cost=r["job_cost"] or 0, has_clip=bool(r["has_data"]),
                        created_at=r["job_created"] or r["created_at"])
            if status == "failed" and r["job_error"]:
                try:
                    item["error"] = (json.loads(r["job_error"]) or {}).get("message")
                except ValueError:
                    pass
        out.append(item)
    return out


def content(db: Database, user_id: int, media_id: str):
    return db.one("SELECT mime, data FROM playground_media WHERE id=? AND user_id=? AND data IS NOT NULL",
                  (media_id, user_id))


def delete(db: Database, user_id: int, media_id: str) -> bool:
    with db.tx() as c:
        return c.execute("DELETE FROM playground_media WHERE id=? AND user_id=?", (media_id, user_id)).rowcount > 0


# --- activity (2026-12-05): what is still rendering and what just finished --------------------------------------
# The console tells the user when a picture or clip is ready wherever they are (frontend
# mediaActivity.js): a card in the corner, a badge on the Playground link, a system notification.
ETA_DEFAULT = {"video": 100, "image": 25}
ETA_SAMPLE = 20
_eta_cache: dict[str, tuple[int, int]] = {}


def eta_seconds(db: Database, model: str) -> int:
    """How long a clip of this model usually renders: the median of its last ETA_SAMPLE finished
    clips (start to finish), recomputed at most once a minute. The providers report no progress."""
    hit = _eta_cache.get(model)
    t = now()
    if hit and t - hit[1] < 60:
        return hit[0]
    rows = db.all("""SELECT completed_at - started_at AS d FROM video_jobs
                     WHERE public_model=? AND status='completed' AND started_at IS NOT NULL
                       AND completed_at > started_at ORDER BY completed_at DESC LIMIT ?""", (model, ETA_SAMPLE))
    spans = sorted(int(r["d"]) for r in rows if r["d"] and 0 < r["d"] < 1800)
    eta = spans[len(spans) // 2] if spans else ETA_DEFAULT["video"]
    _eta_cache[model] = (eta, t)
    return eta


def activity(db: Database, user_id: int, after: int) -> list[dict]:
    """Console pictures and clips still rendering, and those finished after `after`."""
    clips = db.all(
        """SELECT j.id, j.status, j.public_model, j.created_at, j.started_at, j.completed_at, m.prompt
           FROM video_jobs j JOIN playground_media m ON m.id = j.id AND m.kind = 'video'
           WHERE j.user_id=? AND (j.status IN ('queued','in_progress') OR j.completed_at > ?)
           ORDER BY j.created_at DESC LIMIT 20""", (user_id, after))
    pictures = db.all(
        """SELECT id, status, model, prompt, created_at, started_at, finished_at FROM playground_image_jobs
           WHERE user_id=? AND dismissed=0 AND (status IN ('queued','running') OR finished_at > ?)
           ORDER BY created_at DESC LIMIT 20""", (user_id, after))
    out = []
    for r in clips:
        active = r["status"] in ("queued", "in_progress")
        out.append({"id": r["id"], "kind": "video", "model": r["public_model"], "prompt": (r["prompt"] or "")[:160],
                    "status": "queued" if r["status"] == "queued" else "running" if active else r["status"],
                    "created_at": r["created_at"], "started_at": r["started_at"],
                    "finished_at": None if active else r["completed_at"],
                    "eta_seconds": eta_seconds(db, r["public_model"]) if active else None})
    for r in pictures:
        active = r["status"] in ("queued", "running")
        out.append({"id": r["id"], "media_id": "img_" + r["id"][4:], "kind": "image", "model": r["model"],
                    "prompt": (r["prompt"] or "")[:160], "status": r["status"],
                    "created_at": r["created_at"], "started_at": r["started_at"],
                    "finished_at": None if active else r["finished_at"],
                    "eta_seconds": ETA_DEFAULT["image"] if active else None})
    return out
