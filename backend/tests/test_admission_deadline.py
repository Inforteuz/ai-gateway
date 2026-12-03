import asyncio
import time

import psycopg

from app import admission
from app.db import WRITE_LOCK_KEY

from .conftest import add_key, add_user, reserve


def _reservation(env):
    uid = add_user(env)
    _, key_id = add_key(env, uid)
    reserve(env, uid, key_id, 0, request_id="admission-deadline")


def test_billing_lock_does_not_block_admission(env, pg_dsn):
    _reservation(env)
    with psycopg.connect(pg_dsn) as lock:
        lock.execute("SELECT pg_advisory_xact_lock(%s)", (WRITE_LOCK_KEY,))
        deadline = time.monotonic() + 0.3
        assert admission.register(env.db, "admission-deadline", "primary", "local", deadline)
        assert asyncio.run(admission.wait(env.db, "admission-deadline", "primary", "local", 1, deadline))


def test_provider_lock_obeys_deadline_and_leaves_slot_inactive(env, pg_dsn):
    _reservation(env)
    assert admission.register(env.db, "admission-deadline", "primary", "local")
    with psycopg.connect(pg_dsn) as lock:
        lock.execute("SELECT pg_advisory_xact_lock(%s, %s)", (admission._LOCK_NAMESPACE,
                                                            admission._PROVIDER_LOCKS["local"]))
        deadline = time.monotonic() + 0.1
        assert not asyncio.run(admission.wait(env.db, "admission-deadline", "primary", "local", 1, deadline))
    assert not admission.try_acquire(env.db, "admission-deadline", "primary", "local", 1, deadline)
    assert admission.snapshot(env.db)["local"] == {"active": 0, "queued": 1}
    assert admission.try_acquire(env.db, "admission-deadline", "primary", "local", 1)


def test_registration_timeout_when_reservation_is_locked(env, pg_schema):
    _reservation(env)
    with psycopg.connect(pg_schema) as lock:
        lock.execute("SELECT request_id FROM reservations WHERE request_id = %s FOR UPDATE", ("admission-deadline",))
        deadline = time.monotonic() + 0.1
        assert not admission.register(env.db, "admission-deadline", "primary", "local", deadline)
    assert admission.snapshot(env.db) == {}
