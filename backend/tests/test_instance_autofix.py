"""The cluster clears simple first-run screens by itself (owner's call 2026-12-03).

Measured on prod 2026-12-03: Flow #10 sat on its marketing page ("Create with Google Flow"),
#2 on the same page with a Google "session ended" tab, #16 on Flow's age-restricted page.
The owner wanted the simple ones cleared without VNC, and never a sign-in or a restriction.
"""
import asyncio
import json
import time
import shutil
import subprocess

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


FLOW_CONSENT["dialog_text"] = FLOW_CONSENT["text"]


QWEN_PROMO = {"url": "https://chat.qwen.ai/", "dialog": True,
              "dialog_text": "Create videos up to 45 seconds with HappyWan HappyWan is the world's first model to "
                             "generate long videos Close Not now Try now",
              "text": "New chat Create videos up to 45 seconds with HappyWan",
              "items": [item(0, "Close", in_dialog=True), item(1, "Not now", in_dialog=True),
                        item(2, "Try now", in_dialog=True), item(3, "New chat")]}


def test_qwen_video_promo_is_dismissed_with_not_now_only():
    items, phrase = af.candidates("qwen", QWEN_PROMO)
    assert [i["label"] for i in items] == ["Not now"] and phrase
    # Elsewhere the same notice may only be declined (owner's call 2026-12-24)
    assert [i["label"] for i in af.candidates("gemini", QWEN_PROMO)[0]] == ["Not now"]
    assert af.candidates("someone-else", QWEN_PROMO) == ([], None)


def notice(text, *labels, box=False):
    items = [item(i, label, in_dialog=True) for i, label in enumerate(labels)]
    if box:
        items.append(item(9, "Send me news", "checkbox", checked=False, in_dialog=True))
    return {"url": "https://chatgpt.com/", "dialog": True, "dialog_text": text, "text": text, "items": items}


PLUS_PROMO = notice("Claim your free month of ChatGPT Plus. Then billing starts, cancel your subscription any time.",
                    "Try Plus for $0", "Close dialog")
on_chatgpt = lambda url: af._host(url) == "chatgpt.com"     # noqa: E731


def test_plus_offer_is_only_ever_closed():
    items, phrase = af.candidates("chatgpt", PLUS_PROMO)
    assert [i["label"] for i in items] == ["Close dialog"] and phrase
    # It names a subscription, which stops every other dialog
    assert af.owner_only(PLUS_PROMO, on_chatgpt) == "sensitive_dialog" and af.promo("chatgpt", PLUS_PROMO)
    failed = notice("Your payment failed. Update your subscription.", "Update", "Close")
    assert af.owner_only(failed, on_chatgpt) == "sensitive_dialog" and not af.promo("chatgpt", failed)


def test_an_unknown_notice_is_declined_with_the_most_explicit_refusal():
    pick = lambda st: [i["label"] for i in af.candidates("gemini", st)[0]]     # noqa: E731
    assert pick(notice("Try the new canvas", "Try it", "Close", "Maybe later")) == ["Maybe later"]
    assert pick(notice("Попробуйте новый режим", "Попробовать", "Закрыть")) == ["Закрыть"]
    assert pick(notice("Try the new canvas", "Try it", "Got it")) == []        # nothing here refuses


@pytest.mark.parametrize("state", [
    notice("We updated our Terms of Service", "I agree", "Close"),
    notice("Allow notifications? This needs your permission", "Allow", "Not now"),
    notice("Мы обновили политику конфиденциальности", "Принять", "Закрыть"),
    notice("Discard unsaved changes?", "Discard", "Close"),
    notice("Suspicious activity on your account", "Review", "Dismiss"),
    notice("Stay in the loop", "Continue", "Close", box=True),
])
def test_a_dialog_that_asks_for_something_stays_with_the_owner(state):
    assert af.candidates("gemini", state) == ([], None)


def test_known_flow_screens_allow_only_controls_from_their_own_policy():
    assert [i["label"] for i in af.candidates("flow", FLOW_ABOUT)[0]] == ["Create with Google Flow"]
    assert [i["label"] for i in af.candidates("flow", FLOW_CONSENT)[0]] == ["Next"]
    assert af.candidates("qwen", FLOW_CONSENT) == ([], None)
    terms = {**FLOW_CONSENT, "items": [
        item(0, "I agree to the Terms of Service", "checkbox", in_dialog=True),
        item(1, "Next", in_dialog=True),
    ]}
    assert af.candidates("flow", terms)[0][0]["kind"] == "checkbox"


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

    def __init__(self, screens, covered=False, mouse=True, dom=True):
        self.screens, self.clicked = list(screens), []
        self.covered, self.mouse, self.dom = covered, mouse, dom
        self.last_screen, self.dom_clicks = None, 0

    async def evaluate(self, ws, js, timeout=20.0, await_promise=False):
        if js == af.READ_JS:
            self.last_screen = self.screens[0]
            return self.last_screen
        if not self.screens or self.screens[0] is not self.last_screen or self.covered:
            return None
        i, _, mode = js.rsplit("(", 1)[1][:-1].partition(",")
        if mode:
            self.dom_clicks += 1
            if self.dom:
                self.screens.pop(0)
            return True
        return {"x": int(i), "y": 10}

    async def click_at(self, ws, x, y, *, move=True):
        assert not move
        self.clicked.append(next(control["label"] for control in self.screens[0]["items"] if control["i"] == x))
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


@pytest.mark.parametrize("dom,reason", [(True, "ok"), (False, "no_effect")])
def test_mouse_click_without_effect_gets_only_one_checked_retry(monkeypatch, dom, reason):
    page = Page([FLOW_ABOUT], mouse=False, dom=dom)
    res = run(monkeypatch, page)
    assert res["reason"] == reason
    assert page.clicked == ["Create with Google Flow"] and page.dom_clicks == 1


def test_a_sign_in_page_is_left_to_the_owner(monkeypatch):
    page = Page([FLOW_ABOUT, {"url": "https://accounts.google.com/v3/signin/identifier", "text": "Sign in",
                              "dialog": False, "items": [item(0, "Next")]}])
    res = run(monkeypatch, page)
    assert not res["ok"] and res["reason"] == "login" and page.clicked == ["Create with Google Flow"]


def test_unknown_screen_never_asks_model(monkeypatch):
    async def no_ai(*args):
        pytest.fail("an unknown dialog must be left to the owner")

    monkeypatch.setattr(af, "pick_by_ai", no_ai)
    page = Page([{**FLOW_CONSENT, "dialog_text": "An unknown notice"}])
    res = run(monkeypatch, page)
    assert res["reason"] == "unknown_screen" and page.clicked == []


def test_ai_receives_only_public_notice_phrase_and_allowed_labels(monkeypatch):
    page = Page([{**FLOW_CONSENT, "text": "Private content outside the dialog",
                  "dialog_text": "Experience and shape AI tools. Account owner display name.",
                  "items": [item(1, "Next", in_dialog=True), item(2, "Continue", in_dialog=True),
                            item(3, "Sign out", in_dialog=True), item(4, "Next")]}])
    sent = []

    class OfflineModel:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def post(self, url, json=None, headers=None):
            sent.append(json["messages"][1]["content"])
            return httpx.Response(200, request=httpx.Request("POST", url),
                                  json={"choices": [{"message": {"content": '{"click": 2}'}}]})

    monkeypatch.setattr(httpx, "AsyncClient", OfflineModel)
    res = run(monkeypatch, page, ai=dict.fromkeys(("url", "model", "key"), FLOW_ABOUT["url"]))
    assert res["ok"] and page.clicked == ["Continue"]
    assert sent == ["Experience and shape AI tools\n\n1: Next\n2: Continue"]


def test_denials_take_priority_over_known_screens(monkeypatch):
    for state, reason in [
        ({**FLOW_CONSENT, "blocked": True}, "login"),
        ({**FLOW_CONSENT, "dialog_text": FLOW_CONSENT["dialog_text"] + " Update your billing"}, "sensitive_dialog"),
        ({**FLOW_CONSENT, "dialog_text": FLOW_CONSENT["dialog_text"] + " Verify you are human"}, "captcha"),
    ]:
        page = Page([state])
        assert run(monkeypatch, page)["reason"] == reason
        assert not page.clicked


def test_no_mouse_event_if_hit_target_changes(monkeypatch):
    page = Page([FLOW_CONSENT], covered=True)
    assert run(monkeypatch, page)["reason"] == "element_changed_or_covered"
    assert not page.clicked


@pytest.mark.skipif(not shutil.which("node"), reason="the browser guard runs JavaScript")
def test_browser_guard_requires_same_visible_uncovered_node():
    js = r"""
        const assert = require('node:assert/strict');
        const [read, click] = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        let target, hit, domClicks = 0;
        function button() {
          return { isConnected: true, checkVisibility: () => true, innerText: 'Next',
                   getBoundingClientRect: () => ({left: 0, top: 0, width: 40, height: 20}),
                   getAttribute: () => null, matches: () => false, closest: () => null,
                   scrollIntoView() {}, click() { domClicks++; }, contains(e) { return e === this; } };
        }
        global.window = {};
        global.location = { href: '/' };
        global.document = {
          body: { innerText: 'Welcome' },
          querySelectorAll: (selector) => selector.startsWith('button') ? [target] : [],
          elementFromPoint: () => hit,
        };
        target = hit = button();
        eval(read);
        assert.deepEqual(eval(click + '(0)'), {x: 20, y: 10});
        eval(read);
        hit = button();
        assert.equal(eval(click + '(0, true)'), null);
        assert.equal(domClicks, 0);
        target = hit = button();
        eval(read);
        target.matches = () => true;
        assert.equal(eval(click + '(0)'), null);
        target = hit = button();
        eval(read);
        target.checkVisibility = () => false;
        assert.equal(eval(click + '(0)'), null);
        target = hit = button();
        eval(read);
        target.isConnected = false;
        target = hit = button();
        assert.equal(eval(click + '(0)'), null);
    """
    subprocess.run(["node", "-e", js], input=json.dumps([af.READ_JS, af.CLICK_JS]), text=True, check=True)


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


def test_watch_can_deliver_other_alerts_while_a_slow_repair_is_pending(env):
    started, finish = asyncio.Event(), asyncio.Event()
    base = FLOW_ABOUT["url"].removesuffix("/about")

    async def handler(req):
        if req.url.path == "/cluster/attention":
            return httpx.Response(200, json={"instances": json.loads(json.dumps(ATT))})
        started.set()
        await finish.wait()
        return httpx.Response(200, json={"ok": True, "tabs": []})

    async def scenario():
        env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        worker = cw.Autofix()
        args = (env.app, env.db, base, {}, worker)
        try:
            assert await asyncio.wait_for(cw._attention_alerts(*args), 1) == []
            await asyncio.wait_for(started.wait(), 1)
            message, = await asyncio.wait_for(cw._attention_alerts(*args), 1)
            assert "#16 Flow" in message and "#10 Flow" not in message
            finish.set()
            await asyncio.wait_for(asyncio.gather(*worker.pending.values()), 1)
            message, = await cw._attention_alerts(*args)
            assert message.startswith("O'zi tuzatdi: #10 Flow")
        finally:
            await worker.close()
    asyncio.run(scenario())
    row = env.db.one("SELECT ok, detail FROM admin_audit WHERE action='instance_autofix'")
    assert row["ok"] and "(ok)" in row["detail"]


def test_repair_timeout_is_audited_and_tells_the_owner(env):
    base = FLOW_ABOUT["url"].removesuffix("/about")

    def handler(req):
        if req.url.path == "/cluster/attention":
            return httpx.Response(200, json={"instances": json.loads(json.dumps(ATT))})
        raise httpx.ReadTimeout("timed out")

    async def scenario():
        env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        worker = cw.Autofix()
        args = (env.app, env.db, base, {}, worker)
        assert await asyncio.wait_for(cw._attention_alerts(*args), 1) == []
        await asyncio.gather(*worker.pending.values())
        row = env.db.one("SELECT ok, detail FROM admin_audit WHERE action='instance_autofix'")
        assert not row["ok"] and "(timeout)" in row["detail"]
        await cw._attention_alerts(*args)
        message, = await cw._attention_alerts(*args)
        assert "#10 Flow" in message and "tiklash vaqti tugadi" in message
        assert not worker.pending
    asyncio.run(scenario())


def test_autofix_can_be_switched_off(env):
    calls = watch(env, {"ok": True, "tabs": []})
    env.db.set_setting("instance_autofix", "0")
    asyncio.run(cw._attention_alerts(env.app, env.db, FLOW_ABOUT["url"].removesuffix("/about"), {}, cw.Autofix()))
    assert not any(c[1].endswith("/autofix") for c in calls)


def test_an_attempt_that_found_a_login_is_not_repeated_every_half_hour(env):
    # 2026-12-06: a Flow tab needing a login was clicked every 30 min; each click reloaded the tab
    # and the alert flapped all evening. Only the owner can sign in: try again after 6 hours.
    calls = watch(env, {"ok": True, "tabs": []})
    now = int(time.time())
    stored = {f"{it['instance']}:{i.get('model') or '-'}:{i['code']}": {"ts": now - 3600, "why": "login kerak", "reason": "login"}
              for it in ATT for i in it["items"] if i["code"] in cw.AUTOFIX_CODES}
    env.db.set_setting(cw.AUTOFIX_KEY, json.dumps(stored))
    asyncio.run(cw._attention_alerts(env.app, env.db, FLOW_ABOUT["url"].removesuffix("/about"), {}, cw.Autofix()))
    assert not any(c[1].endswith("/autofix") for c in calls)
    stored = {k: {**v, "ts": now - cw.AUTOFIX_OWNER_RETRY - 1} for k, v in stored.items()}
    env.db.set_setting(cw.AUTOFIX_KEY, json.dumps(stored))

    async def again():
        worker = cw.Autofix()
        await cw._attention_alerts(env.app, env.db, FLOW_ABOUT["url"].removesuffix("/about"), {}, worker)
        await asyncio.gather(*worker.pending.values())
    asyncio.run(again())
    assert any(c[1].endswith("/autofix") for c in calls)
