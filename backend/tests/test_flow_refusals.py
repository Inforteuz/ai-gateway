"""Four accounts failed two clips on 2026-12-26, each for a reason of its own: Flow refused the description
(and said why, unread), Flow failed without a reason, the home page was black, the send button did nothing."""
import asyncio

import pytest

from cluster import server
from cluster.adapters import flow_adapter
from cluster.adapters.flow_adapter import FlowAdapter, FlowError, refusal

from .test_flow_video import MP4, _FakeFlow, _post, _Worker, clean  # noqa: F401

THIRD = ("warning Failed I can't generate the video you requested right now due to interests of third-party content "
         "providers. Please edit your prompt and try again.")
PLAIN = ("warning Ошибка Не удалось сгенерировать видео. Бонусы за эту генерацию будут возвращены. Они поступят на ваш счет "
         "в течение нескольких минут. При необходимости проверьте статус .")


@pytest.mark.parametrize("words, code", [
    (THIRD, "others_content"), (PLAIN, None), ("Failed to generate the video. Your credits will be returned.", None),
    ("Failed This prompt might violate our policies.", "content_refused"),
    ("Ошибка Запрос нарушает правила. Измените запрос.", "content_refused"),
    ("I'll draw a policy meeting about third-party guidelines", None), ("", None)])
def test_the_reason_is_read_from_flows_own_words(words, code):
    assert refusal(words) == code


class _Page(FlowAdapter):
    def __init__(self, body):
        super().__init__()
        self.body = body

    async def _js(self, ws, expr, timeout=15.0, await_promise=False):
        return self.body


def test_only_words_after_this_prompt_count(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(flow_adapter.asyncio, "sleep", no_sleep)
    sent = "Generate exactly 1 video. Video description: a red boat"
    why = lambda body, tile="Failed": asyncio.run(_Page(body)._why_failed(None, sent, {"why": tile}))   # noqa: E731
    assert why(f"{sent}\n{THIRD}") == "others_content"
    assert why(f"old prompt\n{THIRD}\n{sent}\n{PLAIN}") == "generation_failed"
    assert why("", THIRD) == "others_content"


def _tab(port, error=None):
    return _Worker(port, f"flow-{port}", "flow", "ws://unused", _FakeFlow(result=None if error else MP4, error=error))


def _asked(tabs):
    return [len(t.adapter.calls) for t in tabs]


@pytest.mark.parametrize("code", ["others_content", "content_refused"])
def test_a_refused_description_is_not_asked_of_another_account(code):
    tabs = [_tab(1, FlowError(code, "x")), _tab(2)]
    tabs[1].last_used = 9e9
    r = _post(tabs, {"prompt": "x"})
    err = r.json()["error"]
    assert r.status_code == 400 and err["code"] == "content_refused" and _asked(tabs) == [1, 0]
    assert "flow" not in err["message"].lower() and "google" not in err["message"].lower()


def test_a_failure_without_a_reason_gets_one_more_account():
    tabs = [_tab(1, FlowError("generation_failed", "x")), _tab(2)]
    tabs[1].last_used = 9e9
    assert _post(tabs, {"prompt": "x"}).status_code == 200
    tabs = [_tab(n, FlowError("generation_failed", "x")) for n in (1, 2, 3)]
    assert _post(tabs, {"prompt": "x"}).status_code == 502 and sum(_asked(tabs)) == 2


def test_a_page_that_did_not_start_leaves_room_for_the_next_failure():
    # 13:13: one account never took the prompt, the next one failed, and nobody else was asked
    tabs = [_tab(1, FlowError("generation_not_started", "x")), _tab(2, FlowError("generation_failed", "x")), _tab(3)]
    for i, t in enumerate(tabs):
        t.last_used = float(i)
    assert _post(tabs, {"prompt": "x"}).status_code == 200 and _asked(tabs) == [1, 1, 1]


def test_no_third_try_when_the_gateway_would_not_wait(monkeypatch):
    monkeypatch.setattr(server, "_VIDEO_RETRY_WITHIN", -1.0)
    tabs = [_tab(1, FlowError("generation_failed", "x")), _tab(2)]
    tabs[1].last_used = 9e9
    assert _post(tabs, {"prompt": "x"}).status_code == 502 and _asked(tabs) == [1, 0]


class _Stuck(FlowAdapter):
    """A page that types the prompt and ignores the send button until it is loaded again."""

    def __init__(self, after_reload):
        super().__init__()
        self.sent, self.loads, self.after, self.shown = 0, 0, after_reload, 2

    async def _js(self, ws, expr, timeout=15.0, await_promise=False):
        return "" if "innerText" in expr else 0

    async def _nothing(self, *a, **k):
        return None
    ensure_project = drop_leftover_ingredients = close_picker = attach_image = _nothing

    async def _project_url(self, ws):
        return "https://flow.google.com/project/x"

    async def goto(self, ws, url):
        self.loads += 1
        self.shown = self.after

    async def tiles(self, ws):
        return [{"thumb": True, "pct": None, "label": "a"}] * self.shown

    async def _send(self, ws, text):
        self.sent += 1
        if not self.loads:
            raise FlowError("generation_not_started", "Flow did not take the prompt")
        self.shown += 1

    async def _download_newest(self, ws):
        return MP4


def test_a_page_that_ignores_the_button_is_loaded_again_once(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(flow_adapter.asyncio, "sleep", no_sleep)
    page = _Stuck(after_reload=2)
    assert asyncio.run(page.generate_video(None, "a boat"))[0] == MP4 and (page.sent, page.loads) == (2, 1)
    # One clip more after the reload: it had started after all, and must not be paid for twice
    page = _Stuck(after_reload=3)
    with pytest.raises(FlowError):
        asyncio.run(page.generate_video(None, "a boat"))
    assert page.sent == 1
    # With a first frame the next account takes it: the image went with the page
    page = _Stuck(after_reload=2)
    with pytest.raises(FlowError):
        asyncio.run(page.generate_video(None, "a boat", image_path="/x.png"))
    assert page.loads == 0


@pytest.mark.parametrize("before, now, new", [
    ("abcdef", "abcdef", False), ("abcdef", "Nabcde", True), ("abcdef", "Nabcdef", True), ("", "N", True), ("", "", False),
    ("a", "a", False), ("a", "Na", True), ("ab", "Na", True), ("aaaa", "aaaa", False), ("abc", "ab", False), ("abcd", "Xbcd", False)])
def test_a_new_clip_is_seen_in_a_full_grid(before, now, new):
    tiles = lambda s: [{"label": c} for c in s]     # noqa: E731
    assert flow_adapter.new_clip(tiles(before), tiles(now)) is new
