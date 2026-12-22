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
        return True


@pytest.fixture(autouse=True)
def _page(monkeypatch):
    async def click_text(ws, texts, timeout=10.0):
        assert texts == flow_adapter.NEW_PROJECT
        if not (ws.shown and ws.button):
            return False
        ws.did.append("new")
        ws.url = PROJECT
        return True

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
