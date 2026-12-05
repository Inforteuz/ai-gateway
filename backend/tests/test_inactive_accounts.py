"""Sign-ups with no activity are archived after `inactive_account_days` (owner's call 2026-12-05)."""
from app import billing, inactive_accounts
from app.db import now

from .conftest import SOM, add_key, add_user

DAY = 86400


def _age(env, uid, days, *, login_days_ago=None):
    t = now()
    login = None if login_days_ago is None else t - login_days_ago * DAY
    with env.db.tx() as c:
        c.execute("UPDATE users SET created_at=?, last_login_at=? WHERE id=?", (t - days * DAY, login, uid))
        c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))


def _status(env, uid):
    return env.db.one("SELECT status FROM users WHERE id=?", (uid,))["status"]


def test_a_silent_sign_up_is_archived_after_five_days_and_its_keys_revoked(env):
    env.db.set_setting("inactive_account_days", "5")
    uid = add_user(env, "bot@test.uz")
    billing.credit(env.db, user_id=uid, amount=10_000 * SOM, kind="bonus", note="Boshlang'ich mablag'")
    _, key_id = add_key(env, uid)
    _age(env, uid, 6, login_days_ago=6)
    assert inactive_accounts.archive_inactive(env.db) == [uid]
    assert _status(env, uid) == "archived"
    assert env.db.one("SELECT status FROM api_keys WHERE id=?", (key_id,))["status"] == "revoked"
    assert env.db.scalar("SELECT COUNT(*) FROM admin_audit WHERE action='user_archive_inactive'") == 1


def test_any_trace_of_a_person_keeps_the_account(env):
    env.db.set_setting("inactive_account_days", "5")
    young = add_user(env, "young@test.uz")
    _age(env, young, 4)
    asked = add_user(env, "asked@test.uz")
    _, key_id = add_key(env, asked)
    billing.log_rejection(env.db, request_id="req_t1", user_id=asked, key_id=key_id, model="m",
                          endpoint="chat/completions", status_code=429, code="rate_limited", stream=False, ip=None)
    _age(env, asked, 9)
    paid = add_user(env, "paid@test.uz", balance_som=5000)
    _age(env, paid, 9)
    seen = add_user(env, "seen@test.uz")
    _age(env, seen, 9, login_days_ago=1)
    admin = add_user(env, "boss@test.uz", role="admin")
    _age(env, admin, 30)
    assert inactive_accounts.archive_inactive(env.db) == []
    assert {_status(env, u) for u in (young, asked, paid, seen, admin)} == {"active"}


def test_zero_days_switches_it_off(env):
    env.db.set_setting("inactive_account_days", "0")
    uid = add_user(env, "idle@test.uz")
    _age(env, uid, 60)
    assert inactive_accounts.archive_inactive(env.db) == []
    assert _status(env, uid) == "active"
