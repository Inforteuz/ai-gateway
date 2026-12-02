"""Public channel status (app/channels.py) and the hourly check that feeds it (app/model_probe.py)."""
import asyncio
import json
import secrets
import time
import types

import pytest

from app import channels, model_probe
from .conftest import add_model, add_user
from .test_model_probe import _source

HOUR = channels.HOUR
# The middle of the current hour: a check "60 s ago" never slips into the previous hour.
NOW = int(time.time()) // HOUR * HOUR + HOUR // 2


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setitem(channels._cache, "data", None)
    monkeypatch.setattr(channels, "time", types.SimpleNamespace(time=lambda: NOW, monotonic=time.monotonic))


def chain_to(env, model_id, backup):
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to=? WHERE id=?", (backup, model_id))


def probe(env, model_id, ok, ago_s, ms=900):
    with env.db.tx() as c:
        c.execute("INSERT INTO model_probes(model, ts, ok, latency_ms, error) VALUES (?,?,?,?,?)",
                  (model_id, NOW - ago_s, int(ok), ms if ok else None, None if ok else "HTTP 503"))


def request_log(env, uid, model_id, status, ago_s, ms=3000):
    with env.db.tx() as c:
        c.execute("INSERT INTO usage_logs(request_id, user_id, model, endpoint, status_code, latency_ms, created_at) "
                  "VALUES (?,?,?,?,?,?,?)", ("req_" + secrets.token_hex(6), uid, model_id, "chat/completions",
                                             status, ms, NOW - ago_s))


def cards(env, family=None):
    r = env.client.get("/portal/status/channels")
    assert r.status_code == 200, r.text
    body = r.json()
    return body, {c["id"]: c for g in body["groups"] for c in g["items"] if family is None or g["family"] == family}


def test_the_check_covers_the_pool_and_the_reserves_on_the_chain(env, monkeypatch):
    seen = _source(env)
    env.db.set_setting("pool_base_url", "http://key-pool:8088/v1")
    env.db.set_setting("pool_api_key", "pool-key")
    add_model(env, "claude-opus-4-6", upstream="claude-opus-4-6", provider="omni")
    add_model(env, "claude-opus-4-6-zaxira", upstream="backup/claude-opus-4-6", provider="omni", listed=0)
    add_model(env, "reserve-zaxira", upstream="last-resort", provider="external", listed=0)
    add_model(env, "gemini-3.5-flash", upstream="gemini-3.5-flash", provider="pool")
    add_model(env, "unlinked-zaxira", upstream="spare", provider="omni", listed=0)
    chain_to(env, "claude-opus-4-6", "claude-opus-4-6-zaxira")
    chain_to(env, "claude-opus-4-6-zaxira", "reserve-zaxira")
    monkeypatch.setattr(model_probe, "GAP", 0)
    assert asyncio.run(model_probe.probe_once(env.app)) == 3
    sent = {b["model"]: auth for auth, b in seen}
    # The last resort is never checked on a schedule: its credit is limited.
    assert sent == {"claude-opus-4-6": "Bearer omni-key", "backup/claude-opus-4-6": "Bearer omni-key",
                    "gemini-3.5-flash": "Bearer pool-key"}


def test_a_failing_model_answering_through_its_reserve_is_degraded(env):
    add_model(env, "gpt-6.2-sol", upstream="gpt-6.2-sol", provider="omni")
    add_model(env, "gpt-6.2-sol-zaxira", upstream="chatgpt/gpt-6.2-sol", provider="omni", listed=0)
    chain_to(env, "gpt-6.2-sol", "gpt-6.2-sol-zaxira")
    probe(env, "gpt-6.2-sol", True, 2 * HOUR + 60, ms=1200)
    probe(env, "gpt-6.2-sol-zaxira", True, 2 * HOUR + 50)
    probe(env, "gpt-6.2-sol", False, 60)
    probe(env, "gpt-6.2-sol-zaxira", True, 50)
    body, by = cards(env)
    card = by["gpt-6.2-sol"]
    assert card["state"] == "degraded" and card["source"] == "check"
    assert card["history"][-1] == "warn" and card["history"][-3] == "ok"
    assert len(card["history"]) == channels.HISTORY_POINTS
    assert card["latency_ms"] == 1200 and card["uptime"]["7"] == 100.0
    assert [(c["code"], c["state"]) for c in card["channels"]] == [("A", "down"), ("B", "up")]
    # The reserve is a channel of the card, never a card of its own, and its source stays hidden.
    assert "gpt-6.2-sol-zaxira" not in by
    text = json.dumps(body)
    for hidden in ("chatgpt/", "zaxira", "omni", "upstream", "provider"):
        assert hidden not in text, hidden


def test_all_channels_failing_is_down_and_old_checks_say_nothing_about_now(env):
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    add_model(env, "claude-sonnet-5", upstream="claude-sonnet-5", provider="omni")
    probe(env, "grok-4.7", False, 120)
    probe(env, "claude-sonnet-5", True, (channels.FRESH_HOURS + 1) * HOUR)
    _, by = cards(env)
    assert by["grok-4.7"]["state"] == "down" and by["grok-4.7"]["uptime"]["7"] == 0.0
    assert by["claude-sonnet-5"]["state"] == "unknown"
    assert by["claude-sonnet-5"]["uptime"]["7"] == 100.0


def test_uptime_periods_count_their_own_days(env):
    add_model(env, "deepseek-v4-pro", upstream="deepseek-v4-pro", provider="omni")
    probe(env, "deepseek-v4-pro", True, 60)
    probe(env, "deepseek-v4-pro", False, 10 * 86400)
    _, by = cards(env)
    assert by["deepseek-v4-pro"]["uptime"] == {"7": 100.0, "15": 50.0, "30": 50.0}


def test_economy_and_media_cards_come_from_real_traffic(env):
    uid = add_user(env)
    add_model(env, "sable-3.1", upstream="qwen", provider="cluster")
    add_model(env, "sable-4.0", upstream="chatgpt", provider="cluster")
    add_model(env, "sable-image-pro", upstream="image-pro", provider="cluster")
    request_log(env, uid, "sable-3.1", 200, 2 * HOUR, ms=40_000)
    request_log(env, uid, "sable-3.1", 502, 60)
    request_log(env, uid, "sable-3.1", 200, 50, ms=44_000)
    request_log(env, uid, "sable-3.1", 400, 40)          # the client's own mistake is not a failure
    probe(env, "sable-image-pro", True, 3600, ms=31_000)  # a one-off check counts as a request
    _, by = cards(env)
    a = by["sable-3.1"]
    assert a["source"] == "traffic" and a["state"] == "degraded" and a["history"][-1] == "warn"
    assert a["uptime"]["7"] == round(100 * 2 / 3, 2) and a["latency_ms"] == 42_000 and a["channels"] == []
    assert by["sable-4.0"]["state"] == "unknown" and set(by["sable-4.0"]["history"]) == {"none"}
    assert by["sable-image-pro"]["kind"] == "image" and by["sable-image-pro"]["latency_ms"] == 31_000


def test_hidden_and_switched_off_models_get_no_card(env):
    add_model(env, "claude-haiku-5-5", upstream="claude-haiku-5-5", provider="omni")
    add_model(env, "claude-fable-5-2", upstream="qwen4-max", provider="external", enabled=0)
    add_model(env, "reserve-accidentally-listed", provider="omni")
    add_model(env, "gemini-zaxira", upstream="gemini-3.5-flash", provider="pool", listed=0)
    _, by = cards(env)
    assert "claude-haiku-5-5" in by
    assert not {"claude-fable-5-2", "reserve-accidentally-listed", "gemini-zaxira"} & set(by)


def test_a_month_of_checks_is_kept(env):
    add_model(env, "claude-opus-5", upstream="claude-opus-5", provider="omni")
    probe(env, "claude-opus-5", True, 20 * 86400)
    probe(env, "claude-opus-5", True, 32 * 86400)
    model_probe.record(env.db, "claude-opus-5", True, 800, None)
    ages = {int(time.time()) - r["ts"] > 25 * 86400 for r in env.db.all("SELECT ts FROM model_probes")}
    assert env.db.scalar("SELECT count(*) FROM model_probes") == 2 and ages == {False}


def test_one_answer_in_the_hour_is_enough(env):
    # 2026-11-30: a round drifted, two checks fell into one hour, the second failed and the
    # whole hour showed red although the model had answered in it.
    add_model(env, "claude-haiku-4-5", upstream="claude-haiku-4-5", provider="omni")
    probe(env, "claude-haiku-4-5", True, HOUR + 1500)
    probe(env, "claude-haiku-4-5", False, HOUR + 100)
    probe(env, "claude-haiku-4-5", True, 60)
    _, by = cards(env)
    card = by["claude-haiku-4-5"]
    assert card["history"][-2:] == ["ok", "ok"] and card["uptime"]["7"] == 100.0 and card["state"] == "up"


def test_answers_through_the_unchecked_last_reserve_show_degraded(env):
    # The last-resort reserve is never checked on a schedule; clients' answers stand in for it.
    uid = add_user(env)
    add_model(env, "deepseek-v4-pro", upstream="deepseek-v4-pro", provider="omni")
    add_model(env, "deepseek-v4-flash", upstream="deepseek-v4-flash", provider="omni")
    probe(env, "deepseek-v4-pro", False, 2 * HOUR + 60)
    probe(env, "deepseek-v4-pro", False, 600)
    probe(env, "deepseek-v4-flash", False, 600)
    request_log(env, uid, "deepseek-v4-pro", 200, 300)
    request_log(env, uid, "deepseek-v4-flash", 200, 900)     # before the failed check: says nothing
    request_log(env, uid, "deepseek-v4-pro", 400, 200)       # a client's own error: ignored
    _, by = cards(env)
    pro, flash = by["deepseek-v4-pro"], by["deepseek-v4-flash"]
    assert pro["state"] == "degraded" and pro["history"][-1] == "warn" and pro["history"][-3] == "fail"
    assert pro["uptime"]["7"] == 50.0
    assert flash["state"] == "down" and flash["history"][-1] == "warn"


def test_fable_leads_the_claude_family(env):
    """Owner's call 2026-12-01: Fable comes first in its family on the status page and in the catalog."""
    for mid, provider in (("claude-haiku-5-5", "omni"), ("claude-opus-5-5", "omni"),
                          ("claude-fable-5-2", "cluster"), ("claude-fable-5-1", "cluster")):
        add_model(env, mid, upstream="qwen" if provider == "cluster" else mid, provider=provider)
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='claude' WHERE id LIKE 'claude-fable-%' OR id LIKE 'claude-%'")
    data = channels.build(env.db)
    claude = next(g for g in data["groups"] if g["family"] == "claude")
    assert [x["id"] for x in claude["items"]] == ["claude-fable-5-1", "claude-fable-5-2", "claude-haiku-5-5", "claude-opus-5-5"]
    listed = [m["id"] for m in env.client.get("/portal/models").json()["items"]]
    assert listed[:2] == ["claude-fable-5-1", "claude-fable-5-2"]
