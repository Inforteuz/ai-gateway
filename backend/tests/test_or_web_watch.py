"""Telegram alert for signed-out web accounts in the background router."""
import asyncio
import json

import httpx

from app import monitor
from app import or_web_watch as ow


def c(status, error="", ts="2026-12-07T18:54:00Z"):
    return {"status": status, "error": error, "timestamp": ts}


def test_connection_state_rules():
    assert ow.connection_state([]) is None
    assert ow.connection_state([c(200), c(401)]) == "up"
    assert ow.connection_state([c(401), c(401)]) == "down"
    assert ow.connection_state([c(401, "Kimi session is invalid or expired — re-login")]) == "down"
    assert ow.connection_state([c(401, "odd"), c(200)]) is None            # one odd 401: wait
    assert ow.connection_state([c(429), c(401)]) is None
    assert ow.connection_state([c(502)]) is None


def test_diff_lists_new_downs_once_and_recoveries():
    labels = {"a": "kimi-web: Kimi Web (A)", "b": "deepseek-web: main", "c": "chatgpt-web: main"}
    msgs, st = ow.diff({}, {"a": "down", "b": "down", "c": "up"}, labels)
    assert len(msgs) == 1 and "• deepseek-web: main\n• kimi-web: Kimi Web (A)" in msgs[0]
    assert st == {"a": {"down": True}, "b": {"down": True}, "c": {"down": False}}
    msgs, st = ow.diff(st, {"a": "down", "b": None, "c": "up"}, labels)
    assert msgs == [] and st["b"] == {"down": True}                       # unknown keeps the state
    msgs, st = ow.diff(st, {"a": "up", "b": "down", "c": "up"}, labels)
    assert msgs == ["OmniRoute web akkauntlari yana ishlayapti:\n• kimi-web: Kimi Web (A)"]


def _or_app(state):
    def handler(request):
        state["seen"].append(request.url.path + ("?" + request.url.query.decode() if request.url.query else ""))
        assert request.headers["authorization"] == "Bearer mk"
        if request.url.path == "/api/providers":
            return httpx.Response(200, json={"connections": [
                {"id": "k1", "provider": "kimi-web", "name": "Kimi Web (Ali)", "isActive": True},
                {"id": "d1", "provider": "deepseek-web", "name": "main", "isActive": True},
                {"id": "d2", "provider": "deepseek-web", "name": "main-2", "isActive": False},
                {"id": "g1", "provider": "chatgpt", "name": "codex", "isActive": True}], "total": 4})
        if request.url.path == "/api/usage/call-logs":
            p = request.url.params["provider"]
            return httpx.Response(200, json={
                "kimi-web": [c(401, "Kimi session is invalid or expired", "2026-12-07T18:54:13Z") | {"connectionId": "k1"},
                             c(401, "", "2026-12-07T16:53:00Z") | {"connectionId": "k1"}],
                "deepseek-web": [c(200, "", "2026-12-07T18:54:10Z") | {"connectionId": "d1"},
                                 c(401, "", "2026-12-07T18:54:11Z") | {"connectionId": "d2"}],
            }[p])
        return httpx.Response(404)
    return handler


def test_check_once_alerts_signed_out_accounts(env, monkeypatch):
    app, db = env.app, env.db
    db.set_setting("omni_base_url", "http://or:20128/v1")
    db.set_setting("omni_manage_key", "mk")
    sent = []

    async def fake_tg(_app, text):
        sent.append(text)
        return True, ""

    monkeypatch.setattr(monitor, "send_telegram", fake_tg)
    state = {"seen": []}
    real = app.state.ext_http
    app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(_or_app(state)))
    try:
        msgs = asyncio.run(ow.check_once(app))
        assert len(sent) == 1 and "• kimi-web: Kimi Web (Ali)" in sent[0] and "deepseek" not in sent[0]
        assert "/api/usage/call-logs?provider=kimi-web&limit=60" in state["seen"]
        assert not any("chatgpt" in u for u in state["seen"])                # only *-web providers
        st = json.loads(db.get_settings()[ow.STATE_KEY])
        assert st == {"k1": {"down": True}, "d1": {"down": False}}         # inactive d2 ignored
        assert asyncio.run(ow.check_once(app)) == []                        # not repeated
        assert msgs == sent
    finally:
        asyncio.run(app.state.ext_http.aclose())
        app.state.ext_http = real


def test_check_once_quiet_without_manage_key(env):
    env.db.set_setting("omni_manage_key", "")
    assert asyncio.run(ow.check_once(env.app)) == []
