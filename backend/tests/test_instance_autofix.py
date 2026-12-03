"""The cluster clears simple first-run screens by itself (owner's call 2026-12-03).

Measured on prod 2026-12-03: Flow #10 sat on its marketing page ("Create with Google Flow"),
#2 on the same page with a Google "session ended" tab, #16 on Flow's age-restricted page.
The owner wanted the simple ones cleared without VNC, and never a sign-in or a restriction.
"""
import asyncio
import json

import httpx
import pytest

from app import cluster_watch as cw
from cluster import autofix as af

from .test_instances_admin import as_admin, fake_cluster  # noqa: F401


def item(i, label, kind="button", **kw):
    return {"i": i, "kind": kind, "label": label, "href": kw.get("href", ""), "checked": kw.get("checked"),
            "disabled": kw.get("disabled", False), "in_dialog": kw.get("in_dialog", False)}


FLOW_ABOUT = {"url": "https://flow.google.com/about", "dialog": False,
              "text": "Google Flow Your AI creative studio Create with Google Flow Pricing",
              "items": [item(0, "Pricing", "link", href="https://flow.google.com/pricing"),
                        item(1, "Google AI Subscriptions", "link", href="https://one.google.com/ai"),
                        item(2, "Create with Google Flow"), item(3, "Try in Google Flow")]}
FLOW_CONSENT = {"url": "https://flow.google.com/tools/flow", "dialog": True,
                "text": "Experience and shape AI tools. Get marketing emails. Next",
                "items": [item(0, "Send me marketing and research emails", "checkbox", checked=False, in_dialog=True),
                          item(1, "Next", in_dialog=True), item(2, "Sign out")]}
on_flow = lambda url: af._host(url) == "flow.google.com"     # noqa: E731


def test_known_first_run_labels_win_and_opt_ins_stay_unticked():
    assert af.pick_by_rule(FLOW_ABOUT)["label"] == "Create with Google Flow"
    assert af.pick_by_rule(FLOW_CONSENT)["label"] == "Next"          # the marketing box is not ticked
    terms = {**FLOW_CONSENT, "items": [item(0, "I agree to the Terms of Service", "checkbox", checked=False),
                                       item(1, "Next", disabled=True)]}
    assert af.pick_by_rule(terms)["kind"] == "checkbox"


@pytest.mark.parametrize("label", ["Sign out", "Delete account", "Upgrade to Pro", "Subscribe", "Купить", "Выйти",
                                   "Share", "Download app"])
def test_denied_labels_are_never_clicked(label):
    assert not af.allowed(item(0, label), "https://flow.google.com/")


def test_links_to_another_site_are_never_followed():
    assert not af.allowed(item(0, "Continue", "link", href="https://evil.example/x"), "https://flow.google.com/")
    assert af.allowed(item(0, "Continue", "link", href="https://flow.google.com/tools"), "https://flow.google.com/")


@pytest.mark.parametrize("state,reason", [
    ({"url": "https://accounts.google.com/info/sessionexpired", "text": "You're not signed in Try again"}, "login"),
    ({"url": "https://flow.google.com/age-restricted", "text": "ИСПОЛЬЗОВАТЬ FLOW.GOOGLE.COM МОЖНО ТОЛЬКО С 18 ЛЕТ"}, "restricted"),
    ({"url": "https://flow.google.com/", "text": "Please verify you are human"}, "captcha"),
    ({"url": "https://one.google.com/ai", "text": "Plans"}, "off_site"),
])
def test_owner_only_pages_stop_at_once(state, reason):
    assert af.owner_only({**state, "items": []}, on_flow) == reason


class Page:
    """A fake tab: screens change when the expected element is clicked."""

    def __init__(self, screens, mouse=True, dom=True):
        self.screens, self.clicked, self.dom_clicks = list(screens), [], 0
        self.mouse, self.dom = mouse, dom

    async def evaluate(self, ws, js, timeout=20.0, await_promise=False):
        if js == af.READ_JS:
            return self.screens[0]
        if "location.href" in js:                 # _unchanged: what the tab shows now
            return {k: self.screens[0].get(k) for k in ("url", "text")} if self.screens else {"url": "next"}
        if not js.startswith(af.CLICK_JS):        # the DOM click fallback
            self.dom_clicks += 1
            if self.dom:
                self.screens.pop(0)
            return True
        i = int(js.split("})(", 1)[1].split(",", 1)[0])
        self.clicked.append(next(x["label"] for x in self.screens[0]["items"] if x["i"] == i))
        return {"x": 10, "y": 10}

    async def click_at(self, ws, x, y):
        if self.mouse:
            self.screens.pop(0)


class Adapter:
    def __init__(self, page):
        self.page = page

    async def check_session(self, ws, recover=False):
        return (not self.page.screens, "flow_not_onboarded")

    async def page_notice(self, ws, timeout=4.0):
        return None


def run(monkeypatch, page, ai=None):
    monkeypatch.setattr(af.cdp, "evaluate", page.evaluate)
    monkeypatch.setattr(af.cdp, "click_at", page.click_at)
    monkeypatch.setattr(af, "STEP_WAIT", 0)
    return asyncio.run(af.run(None, "flow", Adapter(page), on_flow, ai=ai))


def test_flow_marketing_page_and_consent_are_clicked_through(monkeypatch):
    page = Page([FLOW_ABOUT, FLOW_CONSENT])
    res = run(monkeypatch, page)
    assert res["ok"] and page.clicked == ["Create with Google Flow", "Next"]
    assert [c["by"] for c in res["clicks"]] == ["rule", "rule"]


def test_a_mouse_click_the_tab_ignores_is_repeated_as_a_dom_click(monkeypatch):
    page = Page([FLOW_ABOUT], mouse=False)
    res = run(monkeypatch, page)
    assert res["ok"] and page.clicked == ["Create with Google Flow"] and page.dom_clicks == 1


def test_a_click_that_changes_nothing_stops_instead_of_repeating(monkeypatch):
    page = Page([FLOW_ABOUT], mouse=False, dom=False)
    res = run(monkeypatch, page)
    assert not res["ok"] and res["reason"] == "no_effect"
    assert page.clicked == ["Create with Google Flow"] and page.dom_clicks == 1


def test_a_sign_in_page_is_left_to_the_owner(monkeypatch):
    page = Page([FLOW_ABOUT, {"url": "https://accounts.google.com/v3/signin/identifier", "text": "Sign in",
                              "dialog": False, "items": [item(0, "Next")]}])
    res = run(monkeypatch, page)
    assert not res["ok"] and res["reason"] == "login" and page.clicked == ["Create with Google Flow"]


def test_unknown_screen_asks_the_model_once_and_checks_its_answer(monkeypatch):
    odd = {"url": "https://flow.google.com/welcome", "dialog": True, "text": "Welcome to Flow",
           "items": [item(0, "Sign out"), item(1, "Let me in", in_dialog=True)]}
    asked = []

    async def post(self, url, json=None, headers=None):
        asked.append(json)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"click": 1, "why": "enter"}'}}]})
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    page = Page([odd])
    res = run(monkeypatch, page, ai={"url": "http://or/v1", "key": "k", "model": "m"})
    assert res["ok"] and page.clicked == ["Let me in"] and res["clicks"][0]["by"] == "ai"
    assert "Sign out" not in asked[0]["messages"][1]["content"]       # denied elements are not even offered


def test_a_model_answer_outside_the_allowed_list_is_ignored(monkeypatch):
    odd = {"url": "https://flow.google.com/welcome", "dialog": True, "text": "Welcome",
           "items": [item(0, "Sign out"), item(1, "Let me in")]}

    async def post(self, url, json=None, headers=None):
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"click": 0}'}}]})
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    page = Page([odd])
    res = run(monkeypatch, page, ai={"url": "http://or/v1", "key": "k", "model": "m"})
    assert not res["ok"] and page.clicked == [] and res["reason"].startswith("nothing_to_click")


ATT = [{"instance": 10, "items": [{"model": "flow", "code": "flow_not_onboarded"}]},
       {"instance": 16, "items": [{"model": "flow", "code": "flow_restricted"}]}]


def watch(env, autofix_reply):
    as_admin(env)
    env.db.set_setting("autofix_model", "")       # rules only in these tests

    def handler(req):
        if req.url.path == "/cluster/attention":
            return httpx.Response(200, json={"instances": json.loads(json.dumps(ATT))})
        if req.url.path.endswith("/autofix"):
            return httpx.Response(200, json=autofix_reply)
        return httpx.Response(404)
    return fake_cluster(env, handler)


def test_watch_clears_flow_first_run_before_telling_the_owner(env):
    calls = watch(env, {"ok": True, "tabs": [{"model": "flow", "ok": True, "reason": "ok",
                                               "clicks": [{"label": "Create with Google Flow", "by": "rule"}]}]})
    msgs = asyncio.run(cw._attention_alerts(env.app, env.db, "http://cluster", {}))
    assert msgs == ["O'zi tuzatdi: #10 Flow: Flow birinchi kirish ekranlari o'tilmagan (Create with Google Flow)"]
    assert [c[1] for c in calls].count("/cluster/instances/10/autofix") == 1
    assert not any("/16/" in c[1] for c in calls)                     # a restriction is never touched
    # The second check: #16 is confirmed and told; #10 is not retried within the window
    msgs = asyncio.run(cw._attention_alerts(env.app, env.db, "http://cluster", {}))
    assert len(msgs) == 1 and "#16 Flow" in msgs[0] and "#10" not in msgs[0]
    assert [c[1] for c in calls].count("/cluster/instances/10/autofix") == 1
    row = env.db.one("SELECT action, ok, detail FROM admin_audit WHERE action='instance_autofix'")
    assert row and row["ok"] and "Create with Google Flow" in row["detail"]


def test_watch_says_what_stopped_the_attempt(env):
    watch(env, {"ok": False, "tabs": [{"model": "flow", "ok": False, "reason": "login", "clicks": []}]})
    assert asyncio.run(cw._attention_alerts(env.app, env.db, "http://cluster", {})) == []
    msgs = asyncio.run(cw._attention_alerts(env.app, env.db, "http://cluster", {}))
    assert "#10 Flow: Flow birinchi kirish ekranlari o'tilmagan (o'zi urindi: login kerak)" in msgs[0]


def test_autofix_can_be_switched_off(env):
    calls = watch(env, {"ok": True, "tabs": []})
    env.db.set_setting("instance_autofix", "0")
    asyncio.run(cw._attention_alerts(env.app, env.db, "http://cluster", {}))
    assert not any(c[1].endswith("/autofix") for c in calls)
