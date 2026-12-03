"""Provider concurrency leases shared across API processes and tied to reservations."""
from __future__ import annotations

import asyncio
import random
import time
from contextlib import contextmanager
from math import ceil

from fastapi.concurrency import run_in_threadpool
from psycopg.errors import LockNotAvailable, QueryCanceled
from psycopg_pool import PoolTimeout

from .db import Conn, now

_LOCK_NAMESPACE = 712031
_PROVIDER_LOCKS = {"local": 1, "cluster": 2, "external": 3}


class DeadlineExpired(Exception):
    pass


def _bound_queries(raw, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DeadlineExpired
    timeout = f"{ceil(remaining * 1000)}ms"
    raw.execute("SELECT set_config('lock_timeout', %s, true), set_config('statement_timeout', %s, true)",
                (timeout, timeout))


@contextmanager
def _lease_transaction(db, deadline):
    # The admission tables do not need the global lock that protects billing.
    seconds = 30 if deadline is None else deadline - time.monotonic()
    if seconds <= 0:
        raise DeadlineExpired
    with db.pool.connection(timeout=seconds) as raw, raw.transaction():
        if deadline is not None:
            _bound_queries(raw, deadline)
        yield Conn(raw, db)
        if deadline is not None and time.monotonic() >= deadline:
            raise DeadlineExpired


def register(db, request_id, role, provider, deadline=None):
    try:
        with _lease_transaction(db, deadline) as c:
            # Key-share locks from the foreign key should never extend the queue deadline.
            c.execute("""INSERT INTO inference_slots(request_id, role, provider, active, created_at)
                VALUES (?,?,?,0,?) ON CONFLICT (request_id, role) DO NOTHING""", (request_id, role, provider, now()))
    except (DeadlineExpired, LockNotAvailable, QueryCanceled, PoolTimeout):
        return False
    return True


def try_acquire(db, request_id, role, provider, limit, deadline=None):
    try:
        with _lease_transaction(db, deadline) as c:
            lock = "pg_try_advisory_xact_lock" if deadline is not None else "pg_advisory_xact_lock"
            locked = c.execute(f"SELECT {lock}(?,?)", (_LOCK_NAMESPACE, _PROVIDER_LOCKS[provider])).fetchone()[0]
            if deadline is not None and not locked:
                return False
            row = c.execute("""SELECT s.active FROM inference_slots s JOIN reservations r USING (request_id)
                WHERE s.request_id=? AND s.role=? AND s.provider=? AND r.expires_at>?""",
                (request_id, role, provider, now())).fetchone()
            if row is None:
                return False
            if row["active"]:
                return True
            n = c.execute("""SELECT COUNT(*) FROM inference_slots s JOIN reservations r USING (request_id)
                WHERE s.provider=? AND s.active=1 AND r.expires_at>?""", (provider, now())).fetchone()[0]
            if n >= max(1, limit):
                return False
            if deadline is not None:
                _bound_queries(c.raw, deadline)
            return bool(c.execute(
                "UPDATE inference_slots SET active=1 WHERE request_id=? AND role=?", (request_id, role)).rowcount)
    except (DeadlineExpired, LockNotAvailable, QueryCanceled, PoolTimeout):
        return False


def release(db, request_id, role):
    db.conn().execute("DELETE FROM inference_slots WHERE request_id=? AND role=?", (request_id, role))


async def wait(db, request_id, role, provider, limit, deadline):
    pause = 0.15
    while time.monotonic() < deadline:
        if await run_in_threadpool(try_acquire, db, request_id, role, provider, limit, deadline):
            if time.monotonic() < deadline:
                return True
            await run_in_threadpool(release, db, request_id, role)
            return False
        await asyncio.sleep(min(pause * random.uniform(0.75, 1.25), max(0, deadline - time.monotonic())))
        pause = min(0.8, pause * 1.5)
    return False


def snapshot(db):
    rows = db.all("""SELECT s.provider, s.active, COUNT(*) n FROM inference_slots s
        JOIN reservations r ON r.request_id=s.request_id WHERE r.expires_at>? GROUP BY s.provider, s.active""", (now(),))
    by_provider = {}
    for row in rows:
        counts = by_provider.setdefault(row["provider"], {"active": 0, "queued": 0})
        counts["active" if row["active"] else "queued"] += row["n"]
    return by_provider
