"""Browser accounts must not stop over small things (owner, 2026-12-28).

Measured on prod that day: a "Got it" window kept a healthy ChatGPT account out for 20 hours, 965 of 968
repairs had failed, the repair's language model had no quota left, and a photo edit spent 76 s on one
account whose send button never came to life.
"""
import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from app import cluster_watch as cw
from cluster import autofix as af
from cluster import pool as pool_mod
from cluster import runmeta
from cluster.adapters import flow_adapter as fa
from cluster.adapters import gemini_adapter as ga

from .test_instance_autofix import Page, item, notice, on_chatgpt
from .test_instances_admin import as_admin, fake_cluster  # noqa: F401

AI = {"url": "https://ai.example/v1", "key": "k", "model": "first"}
NEWS = notice("Meet the new canvas. Write and edit documents side by side.", "Try it", "Got it")


class Tab:
    def __init__(self, page):
        self.page = page

    async def check_session(self, ws, recover=False):
        return not self.page.screens, "dialog"

    async def page_notice(self, ws, timeout=4.0):
        return None


@pytest.fixture
def repair(monkeypatch, tmp_path):
    monkeypatch.setattr(af, "learned", af.Learned(tmp_path / "learned.json"))
    monkeypatch.setattr(af, "STEP_WAIT", 0)

    def run(page, ai=None, model="chatgpt"):
        monkeypatch.setattr(af.cdp, "evaluate", page.evaluate)
        monkeypatch.setattr(af.cdp, "click_at", page.click_at)
        return asyncio.run(af.run(None, model, Tab(page), on_chatgpt, ai=ai))
    return run


def model_says(monkeypatch, *answers):
    """A fake model endpoint: one answer per call, a number is an HTTP error."""
    asked, left = [], list(answers)

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def post(self, url, json=None, headers=None):
            asked.append((json["model"], json["messages"][1]["content"]))
            said, req = left.pop(0), httpx.Request("POST", url)
            if isinstance(said, int):
                return httpx.Response(said, request=req)
            return httpx.Response(200, request=req, json={"choices": [{"message": {"content": said}}]})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    return asked


# --- windows ---------------------------------------------------------------------------------------

def test_the_memory_news_of_chatgpt_is_closed_by_rule(repair):
    page = Page([notice("More relevant, personalized replies ChatGPT is now better at keeping memory up to date, so it "
                        "can be more helpful. Settings Got it Memory may include sensitive info you provide.",
                        "Settings", "Got it", "Learn more")])
    assert repair(page)["ok"] and page.clicked == ["Got it"]


def test_an_unknown_notice_is_judged_once_and_then_remembered(repair, monkeypatch):
    asked = model_says(monkeypatch, '```json\n{"kind": "notice"}\n```')
    page = Page([NEWS])
    res = repair(page, AI)
    assert res["ok"] and page.clicked == ["Got it"] and res["clicks"][0]["by"] == "ai" and len(asked) == 1
    again = Page([NEWS])                         # no model this time
    res = repair(again)
    assert res["ok"] and res["clicks"][0]["by"] == "learned"
    assert json.loads(af.learned.path.read_text())          # survives a restart


def test_a_model_without_quota_is_replaced_by_the_next(repair, monkeypatch):
    asked = model_says(monkeypatch, 429, '{"kind": "notice"}')
    assert repair(Page([NEWS]), {**AI, "backups": ["second"]})["ok"]
    assert [m for m, _ in asked] == ["first", "second"]


@pytest.mark.parametrize("answers,reason", [(['{"kind": "asks"}'], "asks_owner"), (["no idea"], "ai_unavailable"),
                                            (['{"kind": "whatever"}'], "asks_owner"), ([500], "ai_unavailable")])
def test_without_a_clear_yes_nothing_is_pressed(repair, monkeypatch, answers, reason):
    model_says(monkeypatch, *answers)
    page = Page([NEWS])
    res = repair(page, AI)
    assert res["reason"] == reason and page.clicked == [] and not af.learned.data
    assert res["screen"]["buttons"] == ["Try it", "Got it"] and "canvas" in res["screen"]["text"]


@pytest.mark.parametrize("state", [
    notice("We updated our Terms of Service and more things", "Got it"),
    notice("Your payment method has expired, please update it", "Got it"),
    notice("Stay in the loop with news from the team", "Got it", box=True),
    {**notice("Tell us your name so that we can greet you", "Got it"), "fields": 1},
    notice("Meet the new canvas. Write and edit documents.", "Try it", "Continue"),
])
def test_a_window_that_asks_is_never_even_shown_to_the_model(repair, monkeypatch, state):
    asked = model_says(monkeypatch)
    page = Page([state])
    assert not repair(page, AI)["ok"] and page.clicked == [] and asked == []


def test_a_remembered_notice_does_not_open_a_window_that_asks(repair):
    state = notice("We updated our privacy policy for everyone", "Got it")
    af.learned.data[af.fingerprint("chatgpt", state)] = {"label": "Got it"}
    page = Page([state])
    assert repair(page)["reason"] == "unknown_screen" and page.clicked == []


def test_what_leaves_the_browser_carries_no_address_or_key():
    said = af._plain("Hi ali.vali@example.com, order 1234567, key sk-abc123def456ghi")
    assert "example.com" not in said and "1234567" not in said and "abc123" not in said


# --- the watch in the gateway ----------------------------------------------------------------------

def test_the_same_window_is_not_tried_every_half_hour_and_another_one_at_once(env):
    as_admin(env)
    env.db.set_setting("autofix_model", "")
    window, now = ["Old window text"], int(time.time())

    def handler(req):
        if req.url.path == "/cluster/attention":
            return httpx.Response(200, json={"instances": [{"instance": 17, "items": [
                {"model": "chatgpt", "code": "dialog", "dialog": {"text": window[0], "buttons": ["Got it"]}}]}]})
        return httpx.Response(200, json={"ok": False, "tabs": [{"model": "chatgpt", "ok": False, "clicks": [],
                              "reason": "unknown_screen", "screen": {"text": window[0], "buttons": ["Got it"]}}]})
    calls = fake_cluster(env, handler)

    async def check():
        worker = cw.Autofix()
        for _ in range(2):              # the second round stores the result
            await cw._attention_alerts(env.app, env.db, "https://cluster.example", {}, worker)
            await asyncio.gather(*worker.pending.values())
        return sum(c[1].endswith("/autofix") for c in calls)

    assert asyncio.run(check()) == 1
    assert "«Old window text» [Got it]" in env.db.one("SELECT detail FROM admin_audit WHERE action='instance_autofix'")["detail"]
    stored = json.loads(env.db.get_settings()[cw.AUTOFIX_KEY])
    env.db.set_setting(cw.AUTOFIX_KEY, json.dumps({k: {**v, "ts": now - cw.AUTOFIX_RETRY - 60} for k, v in stored.items()}))
    assert asyncio.run(check()) == 1
    window[0] = "A different window"
    assert asyncio.run(check()) == 2


def test_the_repair_model_has_backups(env):
    from .conftest import add_model
    env.db.set_setting("omni_base_url", "https://omni.example/v1")
    env.db.set_setting("omni_api_key", "k")
    for name in ("tired-model", "claude-haiku-5-5", "gpt-6-luna"):
        add_model(env, name, upstream=f"up/{name}", provider="omni")
    got = cw._autofix_ai(env.db, {**env.db.get_settings(), "autofix_model": "tired-model"})
    assert got["ai_model"] == "up/tired-model" and got["ai_backups"] == ["up/claude-haiku-5-5", "up/gpt-6-luna"]
    assert cw._autofix_ai(env.db, {**env.db.get_settings(), "autofix_model": ""}) == {}


# --- a failed send ---------------------------------------------------------------------------------

def tab(monkeypatch, *, sent, page_notice=None, trouble=None, took=0.0, **extra):
    clock = [1000.0]
    calls = SimpleNamespace(sends=0, healed=[])

    @asynccontextmanager
    async def connection():
        yield object()

    async def connect(open_timeout=5):
        return connection()

    async def yes(*a, **k):
        return True

    async def no_op(*a, **k):
        pass

    async def send(ws, text):
        calls.sends += 1
        clock[0] += took
        return sent[calls.sends - 1]

    async def notice_(ws, timeout=4.0):
        return page_notice[0] if page_notice else None

    async def why(ws):
        return trouble or {}

    async def read(ws, timeout):
        return "done"

    monkeypatch.setattr(pool_mod.asyncio, "sleep", no_op)
    monkeypatch.setattr(pool_mod.time, "monotonic", lambda: clock[0])
    fields = dict(wait_for_input=no_op, select_variant=no_op, set_effort=no_op, dismiss_overlays=yes,
                  clear_attachments=no_op, clear_composer_text=no_op, send_prompt=send, read_response=read,
                  detect_challenge=no_op, page_notice=notice_, page_trouble=why)
    w = pool_mod.WorkerTab(19890, "t", "gemini", "ws://unused", SimpleNamespace(**{**fields, **extra}))
    w.connect, w._reuse_clean_chat, w._lookup_ws_url = connect, yes, lambda: w.ws_url
    w.heal_soon = lambda why, gap=0: calls.healed.append(why)
    return w, calls


def once(w):
    async def go():
        runmeta.start()
        return await w._run_once("hi", 30)
    return asyncio.run(go())


@pytest.mark.parametrize("took,trouble,sends", [
    (36, {"send": "disabled"}, 1),       # the page refuses: the next account, not the same wait again
    (0.2, {"input": False}, 2),          # the page was not ready yet
    (36, {"send": "covered"}, 2),        # what covered the button was removed
])
def test_a_second_send_only_when_it_can_help(monkeypatch, took, trouble, sends):
    w, calls = tab(monkeypatch, sent=[False, False], trouble=trouble, took=took)
    with pytest.raises(RuntimeError, match="could not type"):
        once(w)
    assert calls.sends == sends and calls.healed == ["send_failed"]


def test_a_window_that_opened_with_the_page_is_closed_before_the_send(monkeypatch):
    shown = [{"kind": "dialog", "modal": True, "text": "News", "buttons": ["Got it"]}]
    w, calls = tab(monkeypatch, sent=[True], page_notice=shown)
    seen = []

    async def fix(ws, model, adapter, site_ok, ai=None):
        assert ai is None and site_ok("https://gemini.google.com/app") and not site_ok("https://chatgpt.com/")
        seen.append(calls.sends)
        shown[0] = None
        return {"ok": True, "clicks": [{"label": "Got it"}]}
    monkeypatch.setattr(pool_mod.autofix, "run", fix)
    assert once(w)[0] == "done" and seen == [0] and calls.healed == []


# --- the repair after a failed request -------------------------------------------------------------

def healing(monkeypatch, why, *, healthy=True, freshen=None, cooldown="", seconds=1800):
    loads = []

    @asynccontextmanager
    async def connection():
        yield object()

    async def connect(open_timeout=5):
        return connection()

    async def fresh(ws):
        loads.append(1)
        if freshen:
            raise freshen

    async def check(ws, recover=True):
        assert recover is False
        return healthy, "ok" if healthy else "login_required"

    async def none(ws, timeout=4.0):
        return None

    w = pool_mod.WorkerTab(19891, "h", "flow", "ws://unused",
                           SimpleNamespace(freshen=fresh, check_session=check, page_notice=none))
    pool_mod._ACCOUNT_BLOCKED.pop(w.account_key, None)
    w.connect = connect
    if cooldown:
        w.set_cooldown(seconds, cooldown)

    async def go():
        for _ in range(3):                      # one repair however many requests fail
            w.heal_soon(why, gap=3600)
        await asyncio.gather(*pool_mod._HEALING)
    try:
        asyncio.run(go())
    finally:
        pool_mod._ACCOUNT_BLOCKED.pop(w.account_key, None)
    return w, loads


def test_a_repaired_video_tab_does_not_rest_for_half_an_hour(monkeypatch):
    w, loads = healing(monkeypatch, "flow:generation_not_started", cooldown="flow:generation_not_started")
    assert loads == [1] and w.cooldown_until - time.time() <= 61


@pytest.mark.parametrize("kw", [
    dict(why="flow:generation_not_started", cooldown="flow:generation_not_started", healthy=False),
    dict(why="flow:flow_unavailable", cooldown="flow:flow_unavailable", freshen=fa.FlowError("flow_unavailable", "no button")),
    dict(why="flow:account_error", cooldown="flow:account_error"),       # the account's own trouble
    dict(why="flow:flow_unavailable", cooldown="quota"),                 # credits ran out meanwhile
])
def test_a_rest_with_a_reason_stays(monkeypatch, kw):
    w, _ = healing(monkeypatch, kw.pop("why"), **kw)
    assert w.cooldown_until - time.time() > 500


@pytest.mark.parametrize("why,error,left", [("send_failed", "send_failed", None), ("timeout", "timeout", "timeout")])
def test_a_fresh_page_clears_a_failed_send_but_not_a_silent_account(monkeypatch, why, error, left):
    real = pool_mod.WorkerTab.apply_probe

    def seeded(self, *a, **k):
        self.last_error = error
        real(self, *a, **k)
    monkeypatch.setattr(pool_mod.WorkerTab, "apply_probe", seeded)
    w, _ = healing(monkeypatch, why)
    assert w.last_error == left


# --- Gemini's send button --------------------------------------------------------------------------

def test_a_send_button_that_stays_disabled_ends_the_wait_once(monkeypatch):
    waits, pressed = [], []

    async def evaluate(ws, js, timeout=0, **k):
        if "setText" in js:
            return 5
        if "'disabled'" in js:
            return "disabled"
        return 5 if ".innerText || '').replace" in js else True

    async def sleep(s):
        waits.append(s)

    async def key(*a, **k):
        pressed.append(a)
    monkeypatch.setattr(ga.cdp, "evaluate", evaluate)
    monkeypatch.setattr(ga.cdp, "key", key)
    monkeypatch.setattr(ga.asyncio, "sleep", sleep)
    assert asyncio.run(ga.GeminiAdapter()._type_and_send(None, "hello")) is False
    assert sum(waits) <= ga.GeminiAdapter.SEND_ENABLE_WAIT and pressed == []


# --- a page of an older version --------------------------------------------------------------------

@pytest.mark.parametrize("alert,healed", [("There is a new version of Venice available. Reload", ["old_page"]),
                                          ("Доступна новая версия. Обновите страницу", ["old_page"]),
                                          ("Loading chats", []), ("", [])])
def test_an_idle_page_that_asks_for_a_reload_gets_one(alert, healed):
    @asynccontextmanager
    async def connection():
        yield object()

    async def connect(open_timeout=5):
        return connection()

    async def check(ws, recover=True):
        return True, "ok"

    async def none(ws, timeout=4.0):
        return None

    async def why(ws):
        return {"alert": alert} if alert else {}
    w = pool_mod.WorkerTab(19892, "v", "venice", "ws://unused",
                           SimpleNamespace(check_session=check, page_notice=none, page_trouble=why))
    w.connect, got = connect, []
    w.heal_soon = lambda why, gap=0: got.append(why)
    pool = object.__new__(pool_mod.ClusterPool)
    pool.workers = [w]
    assert asyncio.run(pool.probe_sessions(force=True)) == {} and got == healed
