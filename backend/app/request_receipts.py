"""A client-supplied operation key claims at most one gateway execution per API key."""
from __future__ import annotations

import hashlib
import re

from . import billing
from .common import FALLBACK_SUFFIX, ApiError
from .db import now

RETENTION = 24 * 60 * 60
REQUEST_ID = re.compile(r"req_[a-f0-9]{24}")


def claim(db, *, key_id, operation_key, endpoint, raw, request_id, owner):
    if not re.fullmatch(r"[!-~]{1,128}", operation_key):
        raise ApiError(400, "invalid_idempotency_key", "Idempotency-Key must contain 1 to 128 visible ASCII characters.")
    digest = hashlib.sha256(operation_key.encode()).hexdigest()
    body = hashlib.sha256(endpoint.encode() + b"\x00" + raw).hexdigest()
    ts = now()
    with db.tx() as c:
        created = c.execute(
            """INSERT INTO api_operations(request_id,key_id,key_digest,body_digest,owner,created_at,expires_at)
               VALUES (?,?,?,?,?,?,?) ON CONFLICT (key_id,key_digest) DO UPDATE
                 SET request_id=EXCLUDED.request_id,body_digest=EXCLUDED.body_digest,owner=EXCLUDED.owner,
                     created_at=EXCLUDED.created_at,expires_at=EXCLUDED.expires_at,status_code=NULL,finished_at=NULL
                 WHERE api_operations.expires_at<=?
               RETURNING request_id""",
            (request_id, key_id, digest, body, owner, ts, ts + RETENTION, ts)).fetchone()
        if created:
            return
        original = c.execute("SELECT request_id,body_digest FROM api_operations WHERE key_id=? AND key_digest=?",
                             (key_id, digest)).fetchone()
    if original["body_digest"] != body:
        raise ApiError(409, "idempotency_conflict", "This Idempotency-Key was used with a different request.")
    old = original["request_id"]
    raise ApiError(409, "duplicate_request", "This request was already accepted. Use its receipt to check the outcome.",
                   headers={"X-Request-Id": old, "Location": f"/v1/requests/{old}"})


def finish(db, request_id, status_code):
    db.conn().execute("UPDATE api_operations SET status_code=?,finished_at=? WHERE request_id=? AND finished_at IS NULL",
                      (status_code, now(), request_id))


def receipt(db, key_id, request_id):
    if not REQUEST_ID.fullmatch(request_id):
        return None
    t = now()
    op = db.one("""SELECT o.status_code,o.finished_at,o.created_at,i.last_seen
                   FROM api_operations o LEFT JOIN app_instances i ON i.owner=o.owner
                   WHERE o.request_id=? AND o.key_id=? AND o.expires_at>?""", (request_id, key_id, t))
    if not op:
        return None
    if op["finished_at"] is None and (op["last_seen"] or 0) >= t - billing.LEASE_STALE_SECONDS:
        return {"id": request_id, "state": "in_progress", "created_at": op["created_at"]}
    rows = db.all("""SELECT status_code,cost,prompt_tokens,completion_tokens
                     FROM usage_logs WHERE key_id=? AND request_id IN (?,?,?) ORDER BY id""",
                  (key_id, request_id, request_id + FALLBACK_SUFFIX, request_id + FALLBACK_SUFFIX * 2))
    status = rows[-1]["status_code"] if rows else op["status_code"]
    outcome = "interrupted" if status in (None, 499) else ("succeeded" if status < 400 else "failed")
    return {"id": request_id, "state": outcome, "status_code": status, "created_at": op["created_at"],
            "cost": sum(r["cost"] for r in rows), "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
            "completion_tokens": sum(r["completion_tokens"] for r in rows)}


def purge(db):
    db.conn().execute("DELETE FROM api_operations WHERE expires_at<=?", (now(),))
