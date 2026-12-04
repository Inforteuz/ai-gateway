"""Durable Playground image jobs share the normal gateway execution and billing path."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from decimal import Decimal, InvalidOperation

import anyio
from fastapi import Request
from fastapi.concurrency import run_in_threadpool

from . import billing, gateway, playground_media
from .common import FALLBACK_SUFFIX, ApiError
from .db import now

log = logging.getLogger("gateway.image_jobs")
JOB_ID = re.compile(r"req_[a-f0-9]{24}")
QUEUE_LIMIT = 15 * 60
KEEP_SECONDS = 24 * 60 * 60
MAX_PER_USER = 2
MAX_QUEUED = 32


def _result_id(job_id):
    return "img_" + job_id[4:]


def enqueue(db, user_id, key_id, payload, operation_id, client_ip):
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
    job_id, ts = "req_" + uuid.uuid4().hex[:24], now()
    with db.tx() as c:
        existing = c.execute("""SELECT id,body_digest FROM playground_image_jobs
                                WHERE user_id=? AND operation_id=?""", (user_id, operation_id)).fetchone()
        if existing:
            if existing["body_digest"] != fingerprint:
                raise ApiError(409, "idempotency_conflict", "Bu amal identifikatori boshqa so‘rov bilan ishlatilgan.",
                               en="This operation ID was used with a different request.")
            return existing["id"]
        count = c.execute("""SELECT COUNT(*) FROM playground_image_jobs WHERE user_id=?
                             AND status IN ('queued','running')""", (user_id,)).fetchone()[0]
        queued = c.execute("SELECT COUNT(*) FROM playground_image_jobs WHERE status='queued'").fetchone()[0]
        if count >= MAX_PER_USER or queued >= MAX_QUEUED:
            raise ApiError(429, "image_queue_full", "Rasmlar navbati band. Birozdan keyin qayta urinib ko‘ring.",
                           en="The image queue is full. Try again shortly.", headers={"Retry-After": "5"})
        c.execute("""INSERT INTO playground_image_jobs(id,user_id,key_id,operation_id,body_digest,model,prompt,
                                                       edited,payload,created_at,client_ip)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                  (job_id, user_id, key_id, operation_id, fingerprint, payload["model"], payload["prompt"],
                   int("image" in payload), encoded, ts, client_ip))
    return job_id


def _out(db, row):
    item = {key: row[key] for key in ("id", "operation_id", "model", "prompt", "edited", "status", "created_at", "started_at",
                                      "status_code", "cost")}
    if row["error"]:
        item["error"] = json.loads(row["error"])
    if row["status"] == "completed":
        media = db.one("SELECT id,mime,url,(data IS NOT NULL) AS stored FROM playground_media WHERE id=? AND user_id=?",
                       (_result_id(row["id"]), row["user_id"]))
        if media:
            item["media"] = {"id": media["id"], "mime": media["mime"],
                             "src": f"/portal/playground/media/{media['id']}/content" if media["stored"] else media["url"]}
    return item


_PUBLIC = """SELECT id,user_id,operation_id,model,prompt,edited,status,created_at,
                    started_at,status_code,cost,error FROM playground_image_jobs"""


def get(db, user_id, job_id):
    row = db.one(_PUBLIC + " WHERE user_id=? AND id=?", (user_id, job_id)) if JOB_ID.fullmatch(job_id) else None
    return _out(db, row) if row else None


def listing(db, user_id):
    rows = db.all(_PUBLIC + " WHERE user_id=? AND dismissed=0 ORDER BY seq DESC LIMIT 60", (user_id,))
    return [{"id": row["id"], "operation_id": row["operation_id"], "status": "completed", "media_id": _result_id(row["id"])}
            if row["status"] == "completed" else _out(db, row) for row in rows]


def dismiss(db, user_id, job_id):
    return JOB_ID.fullmatch(job_id) and db.conn().execute(
        "UPDATE playground_image_jobs SET dismissed=1 WHERE id=? AND user_id=? AND status IN ('completed','failed')",
        (job_id, user_id)).rowcount > 0


def claim(db, owner, limit):
    if not db.scalar("SELECT EXISTS(SELECT 1 FROM playground_image_jobs WHERE status='queued')"):
        return None
    with db.tx() as c:
        count = c.execute("SELECT COUNT(*) FROM playground_image_jobs WHERE status='running'").fetchone()[0]
        if count >= limit:
            return None
        return c.execute(
            """UPDATE playground_image_jobs SET status='running',owner=?,started_at=?,refund_managed=TRUE
               WHERE id=(SELECT id FROM playground_image_jobs WHERE status='queued' AND created_at>=?
                         ORDER BY seq LIMIT 1)
               RETURNING id,user_id,key_id,payload,client_ip""", (owner, now(), now() - QUEUE_LIMIT)).fetchone()


def finish(db, job_id, status_code, error=None):
    with db.tx() as c:
        job = c.execute("""SELECT user_id,refund_managed FROM playground_image_jobs
                           WHERE id=? AND status IN ('queued','running')""", (job_id,)).fetchone()
        if job is None:
            return
        if error is not None and c.execute("SELECT 1 FROM playground_media WHERE id=? AND user_id=?",
                                           (_result_id(job_id), job["user_id"])).fetchone():
            status_code, error = 200, None
        charges = c.execute("""SELECT id,cost FROM usage_logs
                               WHERE user_id=? AND request_id IN (?,?,?) AND cost>0""",
                            (job["user_id"], job_id, job_id + FALLBACK_SUFFIX, job_id + FALLBACK_SUFFIX * 2)).fetchall()
        cost = sum(charge["cost"] for charge in charges)
        # Legacy workers issued unlinked credits. Their interrupted jobs cannot be
        # reconciled automatically without risking a second refund.
        if error is not None and job["refund_managed"]:
            for charge in charges:
                billing.credit_tx(c, user_id=job["user_id"], usage_id=charge["id"],
                                  amount=charge["cost"], kind="refund", note="Rasm saqlanmadi: pul qaytarildi")
                # The original charge remains in the ledger. Usage and limits use the net cost.
                c.execute("UPDATE usage_logs SET cost=0 WHERE id=?", (charge["id"],))
            cost = 0
        c.execute("""UPDATE playground_image_jobs SET status=?,finished_at=?,payload=NULL,owner=NULL,status_code=?,
                        error=?,cost=? WHERE id=?""",
                  ("completed" if error is None else "failed", now(), status_code,
                   json.dumps(error) if error is not None else None, cost, job_id))


def recover(db, owner=None, active_ids=()):
    t = now()
    with db.tx() as c:
        # Take the same lock as claim() before deciding a pending row is abandoned.
        rows = c.execute("""SELECT id,status FROM playground_image_jobs j
                    WHERE (status='queued' AND created_at<?)
                       OR (status='running' AND CASE
                           WHEN j.owner=? THEN NOT (j.id=ANY(CAST(? AS TEXT[])))
                           ELSE NOT EXISTS
                               (SELECT 1 FROM app_instances i WHERE i.owner=j.owner AND i.last_seen>=?)
                           END)""", (t - QUEUE_LIMIT, owner, list(active_ids), t - billing.LEASE_STALE_SECONDS)).fetchall()
        for row in rows:
            finish(db, row["id"], 503, _interrupted(row["status"] == "queued"))
        c.execute("DELETE FROM playground_image_jobs WHERE finished_at<?", (t - KEEP_SECONDS,))


def _interrupted(queued=False):
    return ({"code": "image_queue_timeout", "message": "Rasm navbatda juda uzoq kutdi."} if queued else
            {"code": "image_interrupted", "message": "Rasm tayyorlash to‘xtadi."})


async def render(request, payload, user_id, *, job_id=None):
    request.state.translated_body = json.dumps(payload, ensure_ascii=False).encode()
    edited = "image" in payload
    response = await gateway.proxy(request, "images/edits" if edited else "images/generations")
    if response.status_code != 200 or not getattr(response, "body", None):
        return response
    try:
        cost = int(Decimal(response.headers.get("X-SF-Cost") or "0") * 1_000_000)
    except InvalidOperation:
        cost = 0
    try:
        stored = await run_in_threadpool(
            playground_media.record_image, request.app.state.db, user_id,
            model=payload["model"], prompt=payload["prompt"], size=payload.get("size"),
            edited=edited, response_body=response.body, cost=cost,
            media_id=_result_id(job_id) if job_id else None, job_id=job_id)
    except Exception:
        log.exception("playground history: picture not recorded")
        stored = None
    if stored:
        response.headers["X-SF-Media-Id"] = stored
    return response


async def process(app, job):
    request = Request({"type": "http", "app": app, "method": "POST", "headers": [],
                       "path": "/portal/playground/images/jobs", "client": (job["client_ip"], 0)})
    request.state.playground_key_id = job["key_id"]
    request.state.operation_request_id = job["id"]
    request.state.image_job_id = job["id"]
    status, error = 503, _interrupted()
    try:
        response = await render(request, json.loads(job["payload"]), job["user_id"], job_id=job["id"])
        if response.status_code == 200 and "X-SF-Media-Id" in response.headers:
            status, error = 200, None
        else:
            status = response.status_code if response.status_code >= 400 else 503
    except ApiError as exc:
        status, error = exc.status, exc.body()["error"]
    except Exception as exc:
        log.warning("image job failed id=%s error=%s", job["id"], type(exc).__name__)
    finally:
        with anyio.CancelScope(shield=True):
            await run_in_threadpool(finish, app.state.db, job["id"], status, error)


async def worker(app):
    state = app.state
    limit = state.config.playground_image_workers
    running = {}
    next_recover = 0.
    try:
        while True:
            state.image_wakeup.clear()
            try:
                if time.monotonic() >= next_recover:
                    # A failed finalization can leave a job owned by this live process
                    # even after its task exits. Recover it without waiting for a restart.
                    await run_in_threadpool(recover, state.db, state.instance_id, tuple(running))
                    next_recover = time.monotonic() + 30
                while len(running) < limit:
                    job = await run_in_threadpool(claim, state.db, state.instance_id, limit)
                    if not job:
                        break
                    task = asyncio.create_task(process(app, job))
                    running[job["id"]] = task
                    def done(t, job_id=job["id"]):
                        running.pop(job_id, None)
                        state.image_wakeup.set()
                        if not t.cancelled() and t.exception():
                            log.warning("image worker could not save job outcome: %s", type(t.exception()).__name__)
                    task.add_done_callback(done)
            except Exception as exc:
                log.warning("image worker: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(state.image_wakeup.wait(), timeout=2)
            except TimeoutError:
                pass
    finally:
        for task in running.values():
            task.cancel()
        await asyncio.gather(*running.values(), return_exceptions=True)
