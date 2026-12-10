"""Flow's "what's new" announcement no longer stops a clip (2026-12-10).

"Introducing Nano Banana 3!" opened over the project page of every Flow account: a mat-dialog whose
body is an iframe, with "Посмотреть все журналы изменений" and "Начать" outside it. The click on
"Start generation" landed on it, the prompt stayed in the composer and every clip failed with
generation_not_started. The adapter now closes such an announcement (Escape, then its own button)
and never touches a dialog that asks for consent.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from cluster import cdp
from cluster.adapters import flow_adapter
from cluster.adapters.flow_adapter import FlowAdapter, FlowError

BUTTON = {"x": 612.0, "y": 488.0}


@pytest.fixture
def page(monkeypatch):
    """A fake page: `dialog` is open until `closes_on` ("escape", "click" or None) happens."""
    state = {"dialog": True, "closes_on": "escape", "keys": [], "clicks": [], "composer": "", "sends": 0}

    async def key(ws, key_name="Enter", code="Enter", vk=13):
        state["keys"].append(key_name)
        if key_name == "Escape" and state["closes_on"] == "escape":
            state["dialog"] = False

    async def click_at(ws, x, y, *, move=True):
        state["clicks"].append((x, y))
        if (x, y) == (BUTTON["x"], BUTTON["y"]) and state["dialog"] and state["closes_on"] == "click":
            state["dialog"] = False
        elif (x, y) == (10.0, 20.0) and not state["dialog"]:     # the send button, reachable once closed
            state["composer"] = ""
            state["sends"] += 1

    async def no_sleep(_):
        return None

    async def typed(ws, text):
        state["composer"] = text

    monkeypatch.setattr(cdp, "insert_text", typed)
    monkeypatch.setattr(cdp, "key", key)
    monkeypatch.setattr(cdp, "click_at", click_at)
    monkeypatch.setattr(flow_adapter.asyncio, "sleep", no_sleep)
    return state


def _adapter(state) -> FlowAdapter:
    adapter = FlowAdapter()

    async def js(ws, expr, timeout=15.0, await_promise=False):
        if expr == FlowAdapter.CHANGELOG_JS:
            return {"button": BUTTON} if state["dialog"] else None
        if expr == FlowAdapter.SEND_POS_JS:
            return {"x": 10.0, "y": 20.0}
        return True

    async def wait_until(ws, js, timeout, interval=0.1):
        return state["composer"] == "" if "length" in js else True

    async def nothing(*a, **k):
        return True

    adapter._js, adapter.wait_until, adapter._to_front, adapter.clear_composer_text = js, wait_until, nothing, nothing
    return adapter


def test_an_announcement_that_escape_closes_is_closed_without_a_click(page):
    assert asyncio.run(_adapter(page).close_changelog(object())) is True
    assert page["keys"] == ["Escape"] and page["clicks"] == []


def test_an_announcement_that_stays_is_closed_with_its_own_button(page):
    page["closes_on"] = "click"
    assert asyncio.run(_adapter(page).close_changelog(object())) is True
    assert page["clicks"] == [(BUTTON["x"], BUTTON["y"])]


def test_an_announcement_that_will_not_close_rests_the_tab(page):
    page["closes_on"] = None
    with pytest.raises(FlowError) as err:
        asyncio.run(_adapter(page).close_changelog(object()))
    assert err.value.code == "flow_unavailable"


def test_a_page_without_an_announcement_is_left_alone(page):
    page["dialog"] = False
    assert asyncio.run(_adapter(page).close_changelog(object())) is False
    assert page["keys"] == [] and page["clicks"] == []


def test_a_consent_dialog_is_never_taken_for_an_announcement():
    js = FlowAdapter.CHANGELOG_JS
    assert 'input[type="checkbox"]' in js and '[role="radio"]' in js
    assert json.dumps(flow_adapter.CHANGELOG_MARKERS) in js and json.dumps(flow_adapter.CHANGELOG_CLOSE) in js
    assert "журналы изменений" in flow_adapter.CHANGELOG_MARKERS and "Начать" in flow_adapter.CHANGELOG_CLOSE


def test_the_prompt_is_sent_once_the_announcement_that_took_the_click_is_closed(page):
    # The first click lands on the announcement; the adapter closes it and clicks "Start generation" again.
    page["closes_on"] = "click"
    asyncio.run(_adapter(page)._send(object(), "Generate exactly 1 video"))
    assert page["sends"] == 1 and page["composer"] == ""
    assert (BUTTON["x"], BUTTON["y"]) in page["clicks"]
