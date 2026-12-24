"""The new Flow home page (2026-12-22): projects behind a tab, and a guided tour over the page.

The home page got its own composer and "quick flows"; the project list and "New project" moved behind
a "Projects" tab. The adapter looked for them on the page itself, so every clip failed at once with
"Flow home page has no new-project button".
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess

import pytest

from cluster import cdp
from cluster.adapters import flow_adapter
from cluster.adapters.flow_adapter import PROJECT_LINK_JS, PROJECTS_TAB_JS, FlowAdapter, FlowError

PROJECT = "https://flow.google.com/project/8ecf6014-d7e4-43fb-afca-bb9f68b0a6fa"


class _Home(FlowAdapter):
    """A Flow tab on its home page. `tabbed`: projects sit behind the tab; `projects`: how many there are."""

    def __init__(self, tabbed: bool, projects: int, tour: bool = False, button: bool = True):
        super().__init__()
        self.url, self.tabbed, self.projects, self.tour, self.button = "https://flow.google.com/", tabbed, projects, tour, button
        self.shown = not tabbed
        self.did: list[str] = []

    async def _js(self, ws, expr, timeout=15.0, await_promise=False):
        if expr == self.TOUR_JS:
            was, self.tour = self.tour, False
            if was:
                self.did.append("tour")
            return was
        if expr == self.CHANGELOG_JS:
            return None
        if "location.pathname.match" in expr:
            return self.url if "/project/" in self.url else None
        if expr == "location.href":
            return self.url
        if "age-restricted" in expr:
            return False
        if "t.click()" in expr:
            if self.shown or not self.tabbed:
                return False
            self.did.append("tab")
            self.shown = True
            return True
        if "a.click()" in expr:
            if self.shown and self.projects:
                self.did.append("open")
                self.url = PROJECT
                return True
            return False
        raise AssertionError(expr)

    async def wait_until(self, ws, js, timeout, interval=0.1):
        if js == f"!!{PROJECT_LINK_JS}":
            return self.shown and self.projects > 0
        if js == flow_adapter.NEW_PROJECT_JS:
            if not (self.shown and self.button):
                return False
            self.did.append("new")
            self.url = PROJECT
            return True
        return True


@pytest.fixture(autouse=True)
def _page(monkeypatch):
    async def click_text(ws, texts, timeout=10.0):
        raise AssertionError("a mouse click is lost while the Flow tab is in the background")

    async def no_sleep(_):
        return None

    monkeypatch.setattr(cdp, "click_text", click_text)
    monkeypatch.setattr(flow_adapter.asyncio, "sleep", no_sleep)


def _open(home: _Home) -> str:
    return asyncio.run(home.ensure_project(home))      # the adapter doubles as its own page


def test_the_projects_tab_is_opened_and_the_newest_project_reused():
    home = _Home(tabbed=True, projects=2)
    assert _open(home) == PROJECT
    assert home.did == ["tab", "open"]


def test_an_account_without_projects_creates_one_behind_the_tab():
    home = _Home(tabbed=True, projects=0)
    assert _open(home) == PROJECT
    assert home.did == ["tab", "new"]


def test_the_older_home_page_still_works():
    home = _Home(tabbed=False, projects=1)
    assert _open(home) == PROJECT
    assert home.did == ["open"]


def test_a_guided_tour_is_skipped_first():
    home = _Home(tabbed=True, projects=1, tour=True)
    assert _open(home) == PROJECT
    assert home.did == ["tour", "tab", "open"]


def test_a_home_page_without_projects_or_a_button_rests_the_tab():
    with pytest.raises(FlowError) as e:
        _open(_Home(tabbed=True, projects=0, button=False))
    assert e.value.code == "flow_unavailable"


def test_a_tour_that_asks_for_consent_is_left_alone():
    assert 'input[type="checkbox"]' in FlowAdapter.TOUR_JS and 'input[type="radio"]' in FlowAdapter.TOUR_JS
    assert "grid_view" in PROJECTS_TAB_JS      # the tab's icon, the same in every language


def test_an_uploaded_first_frame_is_not_taken_for_the_clip():
    """Run in Node on a fake page: the upload's tile comes first, the clip's tile second."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    page = """
      const tile = (label, image, text) => ({ innerText: text, getAttribute: () => label,
        querySelector: s => s === 'flow-image-tile' ? (image ? {} : null) : s.startsWith('img') ? {} : null });
      const all = [tile('first-frame.jpg', true, ''), tile('Sailboat', false, 'play_circle')];
      globalThis.document = { querySelectorAll: () => all };
      console.log(JSON.stringify([%s, %s.length]));""" % (FlowAdapter.TILES_JS, FlowAdapter.CLIP_TILES_JS)
    out = subprocess.run([node, "-e", page], capture_output=True, text=True, timeout=20, check=True).stdout
    tiles, count = json.loads(out)
    assert count == 1 and [t["label"] for t in tiles] == ["Sailboat"] and tiles[0]["thumb"]


@pytest.mark.parametrize("active, chips, ok", [
    (True, ["cancel"], True),
    (True, ["cancel videocam"], False),       # the previous clip went in instead of the picture
    (True, ["cancel", "cancel videocam"], False),
    (False, ["cancel"], False),               # the picker kept another file selected
])
def test_only_the_uploaded_picture_may_go_into_the_prompt(monkeypatch, active, chips, ok):
    """2026-12-22: "Add to prompt" was pressed while the upload ran and took the project's last clip,
    which may be someone else's. The row of this very file must be selected, and nothing else added."""
    adapter, added = FlowAdapter(), []

    async def js(ws, expr, timeout=15.0, await_promise=False):
        if expr == adapter.INGREDIENTS_JS:
            return chips
        if expr == adapter.UPLOAD_BUTTON_JS:
            return {"x": 5, "y": 6}
        if "asset-title" in expr:
            assert '"frame-1a2b.jpg"' in expr
            return {"x": 1, "y": 2, "ready": True, "selected": active}
        return "closed" if "= false;" in expr else "clicked"

    async def wait_until(ws, expr, timeout, interval=0.1):
        return ".selected" not in expr or active

    async def nothing(*a, **k):
        return {}

    async def click_text(ws, texts, timeout=10.0):
        if texts == flow_adapter.ADD_TO_PROMPT:
            added.append(1)
        return True

    async def event(*a):
        return {"backendNodeId": 7}

    async def no_rights(ws, wait):
        return False

    monkeypatch.setattr(cdp, "call", nothing)
    monkeypatch.setattr(cdp, "click_at", nothing)
    monkeypatch.setattr(cdp, "click_text", click_text)
    adapter._js, adapter.wait_until, adapter._wait_event, adapter._accept_image_rights = js, wait_until, event, no_rights
    run = lambda: asyncio.run(adapter.attach_image(None, "/tmp/x/frame-1a2b.jpg"))
    if ok:
        run()
    else:
        with pytest.raises(FlowError) as e:
            run()
        assert e.value.code == "image_upload_failed"
    assert bool(added) == active


def test_the_agents_own_words_about_credits_are_understood():
    """2026-12-22: the agent answered "You need 24 credits ... you have 16 credits remaining (refreshes ...)";
    the adapter waited two minutes for a clip and reported that nothing had started."""
    from datetime import datetime, timezone
    said = ("You need 24 credits for an 8s 720p video with Omni 1.2 Flash, but you have 16 credits remaining "
            "(refreshes 2026-12-22 21:18 UTC). You can upgrade or get more credits or choose an option below.").lower()
    want = datetime(2026, 12, 22, 21, 18, tzinfo=timezone.utc).timestamp()
    assert flow_adapter.credit_refusals(said) == [want]
    assert flow_adapter.credit_refusals(said + " " + said) == [want, want]       # an old message stays in the chat
    assert flow_adapter.credit_refusals("i'll generate 1 video. you have 40 credits remaining") == []
    # The same refusal, worded differently an hour later on another account
    other = ("This generation requires 24 credits, but you only have 4 credits remaining (refreshing 2026-12-22 21:55 UTC). "
             "You can upgrade or get more credits or switch to a shorter, lower-resolution option below.").lower()
    assert flow_adapter.credit_refusals(other) == [datetime(2026, 12, 22, 21, 55, tzinfo=timezone.utc).timestamp()]
    assert flow_adapter.credit_refusals("it costs 24 credits, and you have only 4 credits left today") == [None]
    assert flow_adapter.credit_refusals("this uses 10 credits, you have 28 credits remaining") == []


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("text, label, pressed", [("add\nNew project", None, True), ("Новый проект", None, True), ("add", "New project", True),
                                                  ("New project ideas", None, False), ("Create an ad", None, False)])
def test_the_new_project_button_is_pressed_by_its_own_words(text, label, pressed):
    script = f"""let n = 0; const b = {{innerText: {json.dumps(text)}, offsetWidth: 9, disabled: false,
        getAttribute: () => {json.dumps(label)}, click: () => {{ n++; }}}};
        globalThis.document = {{querySelectorAll: () => [b]}};
        const r = {flow_adapter.NEW_PROJECT_JS}; console.log(JSON.stringify([r, n]));"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert json.loads(out.stdout) == [pressed, int(pressed)], out.stderr


def _checked(tour=False, changelog=False, recover=True, broken=False):
    did = []

    class Tab(FlowAdapter):
        async def _js(self, ws, expr, timeout=15.0, await_promise=False):
            if broken and "location.host" not in expr:
                raise RuntimeError("the page went away")
            if expr == self.TOUR_JS:
                did.append("tour")
                return tour
            if expr == self.CHANGELOG_JS:
                did.append("changelog")
                return {"button": {"x": 1, "y": 1}} if changelog else None
            return {"host": "flow.google.com", "path": "/", "consent": False, "signin": False}

        async def detect_challenge(self, ws):
            return None

        async def _to_front(self, ws, timeout=5.0):
            raise AssertionError("a check must not take the browser's front")

    return asyncio.run(Tab().check_session(None, recover=recover)), did


def test_the_session_check_closes_a_tour_that_keeps_the_account_out(monkeypatch):
    """2026-12-24: the tour counted as a dialog over the page, so #1 got no clips, and only a clip closed it."""
    async def key(*a):
        return None
    monkeypatch.setattr(cdp, "key", key)
    assert _checked(tour=True) == ((True, "ok"), ["tour", "changelog"])
    assert _checked(changelog=True)[0] == (True, "ok")              # Escape did not close it: left as it is
    assert _checked(tour=True, recover=False) == ((True, "ok"), [])     # a read-only look touches nothing
    assert _checked(broken=True)[0] == (True, "ok")
