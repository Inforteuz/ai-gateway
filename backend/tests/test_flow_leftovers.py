"""An ingredient left in Flow's composer never goes out with the next clip (2026-12-10).

A clip's prompt was not taken (an announcement covered the page) and its ingredient stayed in the
composer. clear_composer_text empties the text only, so the next request, another client's, went
out with that ingredient. The adapter now removes leftover chips before anything else, and a chip
that will not go rests the tab instead of leaking into the next clip.
"""
from __future__ import annotations

import asyncio

import pytest

from cluster import cdp
from cluster.adapters import flow_adapter
from cluster.adapters.flow_adapter import FlowAdapter, FlowError


@pytest.fixture
def composer(monkeypatch):
    state = {"chips": [{"x": 30.0, "y": 400.0}, {"x": 90.0, "y": 400.0}], "stuck": False, "clicks": []}

    async def click_at(ws, x, y, *, move=True):
        state["clicks"].append((x, y))
        if not state["stuck"]:
            state["chips"] = [c for c in state["chips"] if (c["x"], c["y"]) != (x, y)]

    async def no_sleep(_):
        return None

    monkeypatch.setattr(cdp, "click_at", click_at)
    monkeypatch.setattr(flow_adapter.asyncio, "sleep", no_sleep)
    return state


def _adapter(state) -> FlowAdapter:
    adapter = FlowAdapter()

    async def js(ws, expr, timeout=15.0, await_promise=False):
        assert expr == FlowAdapter.LEFTOVER_INGREDIENTS_JS
        return list(state["chips"])

    async def front(ws, timeout=5.0):
        return True

    adapter._js, adapter._to_front = js, front
    return adapter


def test_leftover_ingredients_are_removed_one_by_one(composer):
    assert asyncio.run(_adapter(composer).drop_leftover_ingredients(object())) == 2
    assert composer["chips"] == [] and composer["clicks"] == [(30.0, 400.0), (90.0, 400.0)]


def test_a_clean_composer_is_not_touched(composer):
    composer["chips"] = []
    assert asyncio.run(_adapter(composer).drop_leftover_ingredients(object())) == 0
    assert composer["clicks"] == []


def test_an_ingredient_that_will_not_go_rests_the_tab(composer):
    composer["stuck"] = True
    with pytest.raises(FlowError) as err:
        asyncio.run(_adapter(composer).drop_leftover_ingredients(object()))
    assert err.value.code == "flow_unavailable"


def test_only_removable_chips_in_the_composer_are_clicked():
    js = FlowAdapter.LEFTOVER_INGREDIENTS_JS
    assert "'cancel'" in js and "ингредиент|ingredient" in js and "contenteditable" in js


def test_leftovers_go_before_the_new_picture_is_attached():
    adapter, calls = FlowAdapter(), []

    def step(name, result=None):
        async def run(*a, **k):
            calls.append(name)
            if name == "send":
                raise FlowError("generation_not_started", "stop here")
            return result
        return run

    adapter.ensure_project = step("project", "https://flow.google.com/project/x")
    adapter.drop_leftover_ingredients = step("drop", 0)
    adapter.tiles, adapter._js = step("tiles", []), step("js", "")
    adapter._agent_errors = step("errors", 0)
    adapter._approvals = step("approvals", 0)
    adapter._to_front = step("front", True)
    adapter.attach_image = step("attach")
    adapter._send = step("send")
    with pytest.raises(FlowError):
        asyncio.run(adapter.generate_video(object(), "a boat", image_path="/tmp/first.png"))
    assert calls.index("drop") < calls.index("attach") < calls.index("send")
    assert calls.index("project") < calls.index("drop")
