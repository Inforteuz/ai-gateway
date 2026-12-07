"""The Telegram alert for the owner's Gemini web accounts behind the pool."""
import asyncio
import json

import httpx

from app import gemini_web_watch as gw
from app import monitor


def test_two_failed_checks_alert_once_then_recovery():
    dead = [{"account": 2, "ok": False, "session_dead": True, "error": "google session expired"}]
    msgs, st = gw.diff({}, dead)
    assert msgs == [] and st == {"2": {"bad": 1, "down": False}}    # one blip: nothing yet
    msgs, st = gw.diff(st, dead)
    assert len(msgs) == 1 and "#2 sessiyasi tugadi" in msgs[0] and "Cookie-Editor" in msgs[0]
    msgs, st = gw.diff(st, dead)
    assert msgs == [] and st["2"]["down"]                             # not repeated
    msgs, st = gw.diff(st, [{"account": 2, "ok": True}])
    assert msgs == ["Gemini akkaunt #2 yana ishlayapti."] and st["2"] == {"bad": 0, "down": False}


def test_unreachable_account_names_the_reason_and_unchecked_keeps_state():
    bad = [{"account": 1, "ok": False, "session_dead": False, "error": "unreachable (URLError)"}]
    _, st = gw.diff({}, bad)
    msgs, st = gw.diff(st, bad)
    assert msgs == ["DIQQAT: Gemini akkaunt #1 ishlamayapti: unreachable (URLError)"]
    msgs, st2 = gw.diff(st, [{"account": 1, "ok": None}])             # pool restarted, not checked yet
    assert msgs == [] and st2 == st
    msgs, _ = gw.diff({"1": "junk"}, [{"account": "x"}, {"ok": True}])
    assert msgs == []


def test_health_url_from_pool_setting():
    assert gw._health_url({"pool_base_url": "http://gemini-pool:8088/v1"}) == "http://gemini-pool:8088/health"
    assert gw._health_url({"pool_base_url": "http://p:1/"}) == "http://p:1/health"
    assert gw._health_url({}) is None


def test_check_once_reads_pool_and_sends_and_persists(env, monkeypatch):
    app = env.app
    db = app.state.db
    db.set_setting("pool_base_url", "http://gemini-pool:8088/v1")
    db.set_setting(gw.STATE_KEY, json.dumps({"3": {"bad": 1, "down": False}}))
    sent = []

    async def fake_tg(_app, text):
        sent.append(text)
        return True, ""

    monkeypatch.setattr(monitor, "send_telegram", fake_tg)
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"status": "ok", "web_accounts": [
            {"account": 3, "ok": False, "session_dead": True, "error": "x"},
            {"account": 4, "ok": True}]})

    real = app.state.ext_http
    app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        msgs = asyncio.run(gw.check_once(app))
        assert seen == ["http://gemini-pool:8088/health"]
        assert len(msgs) == 1 and len(sent) == 1 and "#3" in sent[0]
        st = json.loads(db.get_settings()[gw.STATE_KEY])
        assert st == {"3": {"bad": 2, "down": True}, "4": {"bad": 0, "down": False}}
        assert asyncio.run(gw.check_once(app)) == []                  # same state: no repeat
    finally:
        asyncio.run(app.state.ext_http.aclose())
        app.state.ext_http = real


def test_check_once_quiet_without_pool_or_accounts(env):
    app = env.app
    app.state.db.set_setting("pool_base_url", "")
    assert asyncio.run(gw.check_once(app)) == []
