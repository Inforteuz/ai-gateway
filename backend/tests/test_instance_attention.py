"""What the owner must see on the instances page, and the actions that go with it.

Measured on prod 2026-12-03:
  * Gemini accounts ran out ("Достигнут лимит · Сбросится 08:40") and nobody knew
    until requests failed; a healthy session probe then lifted the quota at once;
  * Flow's consent / privacy screens and a ChatGPT notice sat open on tabs whose
    session check said "ok";
  * a card showed only its first tab, so a Flow problem hid under a healthy Gemini.
"""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx

from app import cluster_watch as cw
from cluster import instances as inst
from cluster import pool as pool_mod
from cluster import settings as ccfg
from cluster.adapters.base_adapter import PAGE_NOTICE_JS, BaseAIAdapter
from cluster.adapters.chatgpt_adapter import ChatGPTAdapter
from cluster.adapters.deepseek_adapter import DeepSeekAdapter
from cluster.adapters.flow_adapter import FLOW_HOME, FlowAdapter
from cluster.adapters.gemini_adapter import GeminiAdapter

from .test_instances_admin import (as_admin, audit_rows, cluster_app, fake_cluster,  # noqa: F401
                                   make_pool, make_worker)
from .conftest import CSRF

LIMIT = {"kind": "limit", "text": "Достигнут лимит · Сбросится 08:40"}
DIALOG = {"kind": "dialog", "text": "Сделайте небольшой перерыв", "buttons": ["OK"], "modal": True}


def fresh(w):
    pool_mod._ACCOUNT_BLOCKED.pop(w.account_key, None)
    return w


# --- worker state ------------------------------------------------------------------

def test_limit_banner_rests_until_reset_and_a_healthy_probe_keeps_it():
    w = fresh(make_worker(9222, GeminiAdapter(), "gemini"))
    now = time.time()
    w.apply_notice({**LIMIT, "reset_at": int(now + 3 * 3600)}, now=now)
    assert w.needs_attention == "quota" and w.last_error == pool_mod.CLASS_QUOTA
    assert abs(w.cooldown_until - (now + 3 * 3600 + 60)) < 3
    w.apply_probe(True, "ok")                      # the session is fine, the limit is not
    assert w.needs_attention == "quota" and w.cooldown_until > now + 3 * 3600
    assert inst.worker_state(w) == inst.STATE_RESTING and not w.is_available()
    snap = inst.snapshot(make_pool(w, ports=(9222,)))[0]["tabs"][0]
    assert snap["cooldown_reason"] == "quota" and snap["notice"]["kind"] == "limit"
    assert snap["attention"] is None               # it ends by itself: not an owner task
    # The banner is gone: the next healthy probe returns the tab
    w.apply_notice(None)
    w.apply_probe(True, "ok")
    assert w.needs_attention is None and w.cooldown_until == 0 and w.is_available()


def test_quota_found_by_a_request_survives_a_healthy_probe_until_it_ends():
    # Prod 2026-12-03: Gemini's image limit ("Limit reached · Resets 08:40") was found after an
    # empty answer at 07:24; the 07:34 probe saw a clean page and sent requests back to it.
    w = fresh(make_worker(9222, GeminiAdapter(), "gemini"))
    w.set_cooldown(ccfg.QUOTA_COOLDOWN, reason="quota:limit reached · resets")
    w.needs_attention = "quota"
    w.apply_probe(True, "ok")
    assert w.needs_attention == "quota" and not w.is_available()
    # the owner's manual check may still lift it
    w.apply_probe(True, "ok", clear_rate_limit=True)
    assert w.needs_attention is None and w.is_available()


def test_quota_found_by_a_request_ends_with_its_cooldown():
    w = fresh(make_worker(9222, GeminiAdapter(), "gemini"))
    w.set_cooldown(ccfg.QUOTA_COOLDOWN, reason="quota:достигнут лимит")
    w.needs_attention = "quota"
    over = time.time() - 1                         # the hour is over (tab and account)
    w._cooldown_until = over
    pool_mod._ACCOUNT_BLOCKED[w.account_key] = (over, w.cooldown_reason)
    w.apply_probe(True, "ok")
    assert w.needs_attention is None and w.is_available()


SUSPENDED = {"kind": "limit", "text": "Due to violation of user policies, your account has been suspended "
                                      "until December 9, 2026 19:11. If you have any questions, please Contact us ."}


def test_dated_suspension_rests_without_asking_the_owner():
    # Prod 2026-12-03 (#6/#15): DeepSeek shows the suspension in place of the input, the probe
    # says no_chat_input, and the owner got "needs attention" every sweep for days.
    w = fresh(make_worker(9228, DeepSeekAdapter(), "deepseek"))
    now = time.time()
    w.apply_notice({**SUSPENDED, "reset_at": int(now + 6 * 86400)}, now=now)
    w.apply_probe(False, "no_chat_input")
    assert w.needs_attention == "quota" and not w.is_available()
    assert abs(w.cooldown_until - (now + 6 * 86400 + 60)) < 3     # a week away is still its own time
    assert inst.attention_code(w) is None
    assert inst.snapshot(make_pool(w, ports=(9228,)))[0]["attention"] == []
    # once the time passes and the page has no notice, a dead input is the owner's again
    w.apply_notice(None)
    w._cooldown_until = 0.0
    pool_mod._ACCOUNT_BLOCKED.pop(w.account_key, None)
    w.apply_probe(False, "no_chat_input")
    assert w.needs_attention == "login" and inst.attention_code(w) == "no_chat_input"


def test_limit_seen_again_does_not_restart_the_cooldown():
    w = fresh(make_worker(9222, GeminiAdapter(), "gemini"))
    now = time.time()
    w.apply_notice({**LIMIT, "reset_at": int(now + 600)}, now=now)
    first = w.cooldown_until
    calls = []
    w.set_cooldown = lambda *a, **k: calls.append(a)
    w.apply_notice({**LIMIT, "reset_at": int(now + 600)}, now=now + 30)
    assert calls == [] and w.cooldown_until == first


def test_limit_without_a_usable_time_uses_the_flat_quota_cooldown():
    w = fresh(make_worker(9222, GeminiAdapter(), "gemini"))
    now = time.time()
    w.apply_notice({**LIMIT, "reset_at": None}, now=now)
    assert abs(w.cooldown_until - (now + ccfg.QUOTA_COOLDOWN)) < 3


def test_modal_dialog_keeps_the_tab_out_until_it_is_gone():
    w = fresh(make_worker(9231, ChatGPTAdapter(), "chatgpt"))
    w.apply_notice(DIALOG)
    w.apply_probe(True, "ok")
    assert not w.is_available() and w.state() == "COOLDOWN"
    assert inst.worker_state(w) == inst.STATE_DIALOG and inst.attention_code(w) == "dialog"
    item = inst.snapshot(make_pool(w, ports=(9231,)))[0]["attention"][0]
    assert item == {"model": "chatgpt", "code": "dialog",
                    "dialog": {"text": "Сделайте небольшой перерыв", "buttons": ["OK"]}}
    w.apply_notice({**DIALOG, "modal": False})    # a non-modal hint does not block
    assert w.is_available() and inst.attention_code(w) is None
    w.apply_notice(None)
    assert w.is_available()


def test_attention_codes_name_the_real_problem():
    w = fresh(make_worker(9223, GeminiAdapter(), "flow"))
    w.apply_probe(False, "flow_not_onboarded")
    w.apply_notice({**DIALOG, "text": "Experience and shape AI tools"})
    item = inst._tab_attention(w)
    assert item["code"] == "flow_not_onboarded" and item["dialog"]["text"].startswith("Experience")
    d = fresh(make_worker(9228, ChatGPTAdapter(), "deepseek"))
    d.apply_probe(False, "no_chat_input")
    assert inst.attention_code(d) == "no_chat_input"
    d.apply_probe(True, "ok")
    d.apply_probe(False, "login_required")
    assert inst.attention_code(d) == "login"


def test_snapshot_shows_every_tab_and_a_missing_flow_tab(monkeypatch):
    monkeypatch.setattr(ccfg, "FLOW_TABS_ENABLED", True)
    g = fresh(make_worker(9222, GeminiAdapter(), "gemini"))
    f = fresh(make_worker(9222, GeminiAdapter(), "flow"))
    f.tab_id = "flowtab1"
    f.apply_probe(False, "flow_restricted")
    lone = fresh(make_worker(9223, GeminiAdapter(), "gemini"))
    pool = make_pool(g, f, lone, ports=(9222, 9223))
    pool.scan_errors = {}
    by = {x["instance"]: x for x in inst.snapshot(pool)}
    assert [t["model"] for t in by[0]["tabs"]] == ["gemini", "flow"]
    assert by[0]["attention"] == [{"model": "flow", "code": "flow_restricted"}]
    assert by[0]["flow_missing"] is False and by[1]["flow_missing"] is True
    assert inst.attention_list(pool) == [
        {"instance": 0, "items": [{"model": "flow", "code": "flow_restricted"}]},
        {"instance": 1, "items": [{"model": "flow", "code": "flow_missing"}]},
    ]


# --- the sweep and the manual probe read the page --------------------------------------

class NoticeAdapter(ChatGPTAdapter):
    def __init__(self, notice, healthy=True):
        super().__init__()
        self._notice, self._healthy = notice, healthy

    async def check_session(self, ws, timeout=5.0, recover=True):
        return self._healthy, "ok" if self._healthy else "login_required"

    async def page_notice(self, ws, timeout=4.0):
        return self._notice


def test_sweep_reads_the_notice_and_a_failing_read_does_not_fail_the_probe():
    seen = fresh(make_worker(9226, NoticeAdapter(DIALOG), "chatgpt"))

    class Broken(NoticeAdapter):
        async def page_notice(self, ws, timeout=4.0):
            raise RuntimeError("page gone")
    broken = fresh(make_worker(9235, Broken(None), "chatgpt"))
    broken.tab_id = "other"
    pool = make_pool(seen, broken, ports=(9226, 9235))
    problems = asyncio.run(pool.probe_sessions())
    assert problems == {}
    assert seen.notice["text"] == DIALOG["text"] and not seen.is_available()
    assert broken.notice is None and broken.last_probe["ok"] is True


def test_manual_probe_reports_an_open_dialog(cluster_app):  # noqa: F811
    w = fresh(make_worker(9222, NoticeAdapter(DIALOG), "chatgpt"))
    r = cluster_app(make_pool(w)).post("/cluster/instances/0/probe")
    assert r.status_code == 200 and r.json()["tabs"] == [{"model": "chatgpt", "ok": False, "reason": "dialog"}]


def test_page_notice_normalises_the_page_result(monkeypatch):
    from cluster.adapters import base_adapter as ba
    replies = iter([{"kind": "dialog", "text": "x" * 500, "buttons": ["a", "b", "c", "d", "e"], "modal": 1},
                    {"kind": "limit", "text": "Limit reached · Resets 8:40 PM", "reset_at": "1796300000"},
                    {"kind": "other"}, "junk"])

    async def evaluate(ws, js, timeout=20.0):
        assert js == PAGE_NOTICE_JS
        return next(replies)
    monkeypatch.setattr(ba.cdp, "evaluate", evaluate)
    a = ChatGPTAdapter()
    d = asyncio.run(a.page_notice(None))
    assert len(d["text"]) == 200 and d["buttons"] == ["a", "b", "c", "d"] and d["modal"] is True
    assert asyncio.run(a.page_notice(None)) == {"kind": "limit", "text": "Limit reached · Resets 8:40 PM",
                                                "reset_at": 1796300000}
    assert asyncio.run(a.page_notice(None)) is None and asyncio.run(a.page_notice(None)) is None


def test_page_notice_script_never_clicks():
    js = PAGE_NOTICE_JS
    assert ".click(" not in js and "dispatchEvent" not in js and "remove(" not in js
    assert hasattr(BaseAIAdapter, "page_notice")


# --- actions -----------------------------------------------------------------------

def _home_adapter(log, a=None):
    a = a or GeminiAdapter()

    async def goto(ws, url):
        log.append(url)

    async def wait_for_input(ws, timeout=10.0, selector=None):
        return True

    async def check_session(ws, timeout=5.0, recover=True):
        return True, "ok"

    async def page_notice(ws, timeout=4.0):
        return None
    a.goto, a.wait_for_input, a.check_session, a.page_notice = goto, wait_for_input, check_session, page_notice
    return a


def test_reload_one_tab_leaves_the_other_alone(cluster_app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(inst.asyncio, "sleep", _no_sleep)
    g_log, f_log = [], []
    g = fresh(make_worker(9222, _home_adapter(g_log), "gemini"))
    f = fresh(make_worker(9222, _home_adapter(f_log, FlowAdapter()), "flow"))
    f.tab_id = "flowtab1"
    client = cluster_app(make_pool(g, f))
    r = client.post("/cluster/instances/0/reload", json={"model": "flow"})
    assert r.status_code == 200 and [t["model"] for t in r.json()["tabs"]] == ["flow"]
    assert f_log == [FLOW_HOME] and not g_log
    r = client.post("/cluster/instances/0/reload", json={"model": "qwen"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "no_such_tab"


async def _no_sleep(_):
    return None


def test_reopen_flow_opens_a_tab_only_where_it_is_missing(cluster_app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(inst.asyncio, "sleep", _no_sleep)
    g = fresh(make_worker(9222, GeminiAdapter(), "gemini"))
    pool = make_pool(g)
    opened = []

    def open_flow_tab(port):
        opened.append(port)
        f = make_worker(port, GeminiAdapter(), "flow")
        f.tab_id = "newflow"
        pool.workers.append(f)
        return True
    pool.open_flow_tab = open_flow_tab
    client = cluster_app(pool)
    r = client.post("/cluster/instances/0/reopen-flow")
    assert r.status_code == 200 and r.json()["ok"] is True and opened == [9222]
    assert inst.LAST_ACTION[9222]["action"] == "reopen_flow"
    r = client.post("/cluster/instances/0/reopen-flow")
    assert r.status_code == 409 and r.json()["error"]["code"] == "flow_present" and opened == [9222]
    chat = make_worker(9223, ChatGPTAdapter(), "chatgpt")
    pool.workers.append(chat)
    r = client.post("/cluster/instances/1/reopen-flow")
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_gemini"


def test_attention_endpoint_lists_only_instances_that_need_the_owner(cluster_app):  # noqa: F811
    ok = fresh(make_worker(9222, ChatGPTAdapter(), "chatgpt"))
    bad = fresh(make_worker(9223, ChatGPTAdapter(), "chatgpt"))
    bad.tab_id = "bad"
    bad.apply_probe(False, "login_required")
    data = cluster_app(make_pool(ok, bad, ports=(9222, 9223))).get("/cluster/attention").json()
    assert data["instances"] == [{"instance": 1, "items": [{"model": "chatgpt", "code": "login"}]}]


# --- app: proxy routes ------------------------------------------------------------------

def test_tab_actions_pass_the_model_and_are_audited(env):
    calls = fake_cluster(env, lambda req: httpx.Response(200, json={"ok": True, "summary": "qayta yuklandi"}))
    as_admin(env)
    r = env.client.post("/portal/admin/instances/16/reload", json={"model": "flow"}, headers=CSRF)
    assert r.status_code == 200
    r = env.client.post("/portal/admin/instances/16/reopen-flow", headers=CSRF)
    assert r.status_code == 200
    r = env.client.post("/portal/admin/instances/16/probe", headers=CSRF)
    assert r.status_code == 200
    assert [(c[1], json.loads(c[2] or b"null")) for c in calls] == [
        ("/cluster/instances/16/reload", {"model": "flow"}),
        ("/cluster/instances/16/reopen-flow", None),
        ("/cluster/instances/16/probe", None),
    ]
    rows = [(a["action"], a["detail"]) for a in audit_rows(env)]
    assert rows == [("reload_tab", "flow: qayta yuklandi"), ("reopen_flow", "qayta yuklandi"),
                    ("probe", "qayta yuklandi")]
    bad = env.client.post("/portal/admin/instances/16/reload", json={"model": "../x"}, headers=CSRF)
    assert bad.status_code in (400, 422)


# --- app: Telegram alerts ---------------------------------------------------------------

ATT = [{"instance": 16, "items": [{"model": "flow", "code": "flow_restricted"}]},
       {"instance": 9, "items": [{"model": "chatgpt", "code": "dialog",
                                  "dialog": {"text": "More relevant, personalized replies", "buttons": ["Got it"]}}]}]


def test_alert_after_two_checks_once_and_fixed_once():
    new, fixed, st = cw.attention_diff({}, ATT, 1000)
    assert new == [] and fixed == []                       # one sighting can be a passing state
    new, fixed, st = cw.attention_diff(st, ATT, 1060)
    assert new == ["#16 Flow: Flow akkauntni cheklagan (yosh cheklovi sahifasi)",
                   "#9 ChatGPT: ochiq oyna javob kutyapti — «More relevant, personalized replies» [Got it]"]
    new, fixed, st = cw.attention_diff(st, ATT, 1120)
    assert new == [] and fixed == []
    # Gone for fewer than ATTENTION_FIX_CONFIRM checks: a flicker, not "fixed"
    t = 1120
    for _ in range(cw.ATTENTION_FIX_CONFIRM - 1):
        t += 60
        new, fixed, st = cw.attention_diff(st, ATT[:1], t)
        assert new == [] and fixed == []
    new, fixed, st = cw.attention_diff(st, ATT[:1], 1180 + 60 * (cw.ATTENTION_FIX_CONFIRM - 1))
    assert new == [] and fixed == [
        "#9 ChatGPT: ochiq oyna javob kutyapti — «More relevant, personalized replies» [Got it]"]
    # It comes back within the anti-flap window: no second alert, and so no second "fixed"
    for t in (1500, 1560):
        new, fixed, st = cw.attention_diff(st, ATT, t)
        assert new == []
    for t in range(1600, 1600 + 60 * cw.ATTENTION_FIX_CONFIRM, 60):
        new, fixed, st = cw.attention_diff(st, ATT[:1], t)
        assert fixed == []
    # Long gone entries are forgotten
    _, _, st = cw.attention_diff(st, [], 1060 + cw.ATTENTION_FORGET + 1)
    assert st == {}


def test_alerts_survive_an_app_restart(env):
    as_admin(env)
    fake_cluster(env, lambda req: httpx.Response(200, json={"instances": ATT[:1]}))
    base, headers = "http://cluster", {}
    assert asyncio.run(cw._attention_alerts(env.app, env.db, base, headers)) == []
    first = asyncio.run(cw._attention_alerts(env.app, env.db, base, headers))
    assert len(first) == 1 and "#16 Flow" in first[0] and "tanilgan ekranlarni" in first[0]
    stored = json.loads(env.db.get_settings()[cw.ATTENTION_KEY])
    assert stored["16:flow:flow_restricted"]["alerted"] is True
    # A restart forgets memory, not the settings table: nothing is sent again
    assert asyncio.run(cw._attention_alerts(env.app, env.db, base, headers)) == []


def test_a_problem_that_flickers_away_for_a_check_is_not_fixed():
    # 2026-12-05: "kutyapti" / "Tuzaldi" in turn every 20-30 minutes for a Flow tab needing a login
    flow = [{"instance": 2, "items": [{"model": "flow", "code": "flow_not_onboarded"}]}]
    sent = []
    st, t = {}, 0
    for minute in range(240):
        seen = flow if minute % 25 not in (0, 1) else []      # gone for two checks every 25 minutes
        new, fixed, st = cw.attention_diff(st, seen, t)
        sent += [("new", x) for x in new] + [("fixed", x) for x in fixed]
        t += 60
    assert [k for k, _ in sent] == ["new"]


def test_a_problem_the_autofix_hides_for_minutes_every_half_hour_alerts_once(monkeypatch):
    # 2026-12-06 evening: every autofix attempt on #2 Flow (login needed) hid the problem for 6+
    # checks, so "Tuzaldi" and "kutyapti" came in turn every 30 minutes.
    flow = [{"instance": 2, "items": [{"model": "flow", "code": "flow_not_onboarded"}]}]
    sent, st, t = [], {}, 0
    for minute in range(5 * 60):
        seen = [] if minute % 30 in range(10, 17) else flow           # hidden for 7 checks every 30 min
        new, fixed, st = cw.attention_diff(st, seen, t)
        sent += [("new", x) for x in new] + [("fixed", x) for x in fixed]
        t += 60
    assert [k for k, _ in sent] == ["new", "fixed"]                   # was 10 messages


def test_a_problem_that_stays_is_reminded_every_six_hours():
    flow = [{"instance": 2, "items": [{"model": "flow", "code": "flow_not_onboarded"}]}]
    sent, st = [], {}
    for minute in range(13 * 60):
        new, fixed, st = cw.attention_diff(st, flow, minute * 60)
        sent += new + fixed
    assert len(sent) == 3                                             # the alert and two reminders
