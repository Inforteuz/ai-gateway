"""An image request the provider refuses ends at once (2026-12-03).

An edit of two photos of a real person got a text refusal from Gemini on every account. Each tab
waited ~42 s, the request moved on to the next tab and ended as a 502 after four tabs and 200 s.
The refusal is now final: no other tab is tried, the tab stays healthy and the client gets 400
image_refused with a message it can act on.

2026-12-04: one Gemini account refused 12 of 12 photo edits in a day while another drew 11 of
12. A refusal can belong to the account, so one other account is tried; two refusals are final.
An account that refuses pictures another account then draws is parked out of image work.
"""
import asyncio
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from cluster import balancer as B
from cluster.pool import ImageRefused
from .conftest import add_key, add_model, add_user, bearer
from .test_audit_regressions import _Worker, _bal, queue_cfg  # noqa: F401  (fixture)


class _Caps:
    tool_calling, vision, files, image_gen, image_edit, temporary_chat = True, True, False, True, True, False


class _Adapter:
    caps = _Caps()

    def clean_text(self, t):
        return t


class _Refusing(_Worker):
    def __init__(self, port, **kw):
        super().__init__(model="gemini", **kw)
        self.browser_port, self.adapter = port, _Adapter()

    async def execute_prompt(self, prompt, timeout, **kw):
        self.total_requests += 1
        raise ImageRefused("gemini: the provider refused the image request")


class _Drawing(_Refusing):
    async def execute_prompt(self, prompt, timeout, **kw):
        self.total_requests += 1
        return "", [("image/png", "aGk=")]


IMG = ["image_gen", "vision", "image_edit"]


def _edit(bal):
    return asyncio.run(bal.execute("edit this photo", "gemini", timeout_per_worker=5,
                                   require=IMG, images_only=True, want_images=True))


def test_two_refusing_accounts_end_the_request_after_two_tries(queue_cfg):
    tabs = [_Refusing(9222), _Refusing(9224), _Refusing(9226)]
    with pytest.raises(B.Refused) as err:
        _edit(_bal(*tabs))
    assert err.value.status == 400 and err.value.code == "image_refused"
    assert sum(t.total_requests for t in tabs) == 2                  # two accounts, not every one
    assert all(t.cooldown_until == 0 for t in tabs)                   # no tab is to blame
    assert all(getattr(t, "image_parked_until", 0) == 0 for t in tabs)


def test_a_lone_refusing_account_still_answers_image_refused(queue_cfg):
    with pytest.raises(B.Refused):
        _edit(_bal(_Refusing(9238)))


def test_an_account_refusal_is_drawn_by_the_next_account(queue_cfg):
    refuser, drawer = _Refusing(9238), _Drawing(9222)
    refuser.total_requests = -1     # picked first: fewest requests
    _text, _model, worker, images = _edit(_bal(refuser, drawer))
    assert worker is drawer and images
    assert refuser.image_refusals == 1 and getattr(refuser, "image_parked_until", 0) == 0


def _auto(bal):
    return asyncio.run(bal.execute("edit this photo", "auto", timeout_per_worker=5,
                                   require=IMG, images_only=True, want_images=True))


def test_the_second_opinion_comes_from_another_provider(queue_cfg):
    # 2026-12-26: two Gemini accounts refused the same photo and the client got 400 with ChatGPT idle
    first, second, other = _Refusing(9222), _Refusing(9223), _Drawing(9226)
    other.model_name = "chatgpt"
    _text, model, worker, images = _auto(_bal(first, second, other))
    assert worker is other and model == "chatgpt" and images
    assert first.total_requests + second.total_requests == 1
    assert not getattr(first, "image_refusals", 0) and not getattr(second, "image_refusals", 0)   # not held against them


def _refusers(reason="unknown"):
    tabs = [_Refusing(9222), _Refusing(9223), _Refusing(9226), _Refusing(9239)]
    for tab in tabs[2:]:
        tab.model_name = "chatgpt"

    async def refuse(self, prompt, timeout, **kw):
        self.total_requests += 1
        error = ImageRefused("refused")
        error.reason = reason
        raise error
    for tab in tabs:
        tab.execute_prompt = refuse.__get__(tab)
    return tabs


@pytest.mark.parametrize(("reason", "tries"), [("unknown", 3), ("question", 3), ("people", 2), ("content", 2)])
def test_how_many_accounts_of_two_providers_are_asked(queue_cfg, reason, tries):
    tabs = _refusers(reason)
    with pytest.raises(B.Refused):
        _auto(_bal(*tabs))
    assert sum(t.total_requests for t in tabs) == tries


def test_an_account_without_pictures_does_not_end_the_request(queue_cfg):
    gemini, _, dud, _ = _refusers()
    works = _Drawing(9239)
    works.model_name, works.total_requests = "chatgpt", 5          # the account without pictures comes first
    _text, _model, worker, images = _auto(_bal(gemini, dud, works))
    assert worker is works and images and dud.image_refusals == 1


def test_a_named_provider_keeps_its_own_accounts(queue_cfg):
    refuser, drawer, other = _Refusing(9238), _Drawing(9222), _Drawing(9226)
    refuser.total_requests, other.model_name = -1, "chatgpt"
    _text, _model, worker, _images = _edit(_bal(refuser, drawer, other))
    assert worker is drawer and other.total_requests == 0


def test_second_attempt_skips_a_sibling_tab_on_the_refusing_port(queue_cfg):
    refuser, sibling, drawer = _Refusing(9238), _Refusing(9238), _Drawing(9222)
    refuser.total_requests, sibling.total_requests = -2, -1
    _text, _model, worker, images = _edit(_bal(refuser, sibling, drawer))
    assert worker is drawer and images
    assert refuser.total_requests == sibling.total_requests == -1


def test_an_account_that_keeps_refusing_is_parked_from_images_only(queue_cfg):
    refuser, sibling, drawer = _Refusing(9238), _Refusing(9238), _Drawing(9222)
    bal = _bal(refuser, sibling, drawer)
    for _ in range(B.cfg.IMAGE_PARK_AFTER):
        refuser.total_requests = drawer.total_requests - 1   # keep it first in line
        _edit(bal)
    assert refuser.image_parked_until > time.time() + 3600
    assert sibling.image_parked_until == refuser.image_parked_until
    refuser.total_requests = -100
    _edit(bal)
    assert refuser.total_requests == -100                    # parked: not asked for pictures
    assert refuser in bal.pick_candidates("gemini", ())      # chat still goes to it
    assert bal.pick_candidates("gemini", ["image_gen"])[0] is drawer


def test_a_parked_account_is_the_last_resort_when_alone(queue_cfg):
    lone = _Drawing(9238)
    lone.image_parked_until = time.time() + 3600
    _text, _model, worker, images = _edit(_bal(lone))
    assert worker is lone and images


@pytest.mark.parametrize("regular_state", ["busy", "cooldown"])
def test_ready_parked_account_answers_without_waiting_for_regular_account(queue_cfg, monkeypatch, regular_state):
    monkeypatch.setattr(B.cfg, "QUEUE_MAX_WAITING", 0)
    regular, parked = _Drawing(9222), _Drawing(9238)
    parked.image_parked_until = time.time() + 3600
    bal = _bal(regular, parked)

    async def run():
        if regular_state == "busy":
            await regular.lock.acquire()
        else:
            regular.cooldown_until = time.time() + 600
        try:
            return await bal.execute("edit a picture", "gemini", timeout_per_worker=5, require=IMG,
                                     images_only=True, want_images=True)
        finally:
            if regular.lock.locked():
                regular.lock.release()

    _text, _model, worker, images = asyncio.run(run())
    assert worker is parked and images and regular.total_requests == 0


def test_the_client_gets_400_image_refused_and_pays_nothing(env):
    app = FastAPI()

    @app.post("/v1/images/edits")
    async def edits():
        return JSONResponse({"error": {"code": "image_refused", "message": "refused"}}, status_code=400)

    @app.post("/v1/images/generations")
    async def gen():
        return JSONResponse({"error": {"code": "image_refused", "message": "refused"}}, status_code=400)

    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cluster")
    env.db.set_setting("cluster_base_url", "http://cluster/v1")
    env.db.set_setting("fastpath_enabled", "0")
    add_model(env, "img-x", upstream="gemini", provider="cluster")
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/images/generations", headers=bearer(key), json={"model": "img-x", "prompt": "a portrait"})
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert err["code"] == "image_refused" and "refused" in err["message"].lower()
    row = env.db.one("SELECT status_code, cost FROM usage_logs WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,))
    assert row["status_code"] == 400 and not row["cost"]


def test_a_used_up_account_is_a_limit_not_a_refusal(monkeypatch):
    # The same day a Gemini account answered a picture request with only its composer banner
    # "Достигнут лимит · Сбросится 08:40"; that request must move on to another tab.
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from cluster import pool as P

    class _Tab(P.WorkerTab):
        @asynccontextmanager
        async def _ws(self):
            yield SimpleNamespace()

        async def connect(self, open_timeout: float = 10.0):
            return self._ws()

    async def evaluate(ws, js, timeout=5):
        return "Зашли просто так?\nДостигнут лимит · Сбросится 08:40.\nСпросить Gemini"

    monkeypatch.setattr(P.cdp, "evaluate", evaluate)
    tab = _Tab(19907, "gem-q", "gemini", "ws://unused", SimpleNamespace())
    assert asyncio.run(tab._quota_now("a red apple on a table")) == "достигнут лимит"
    assert asyncio.run(tab._quota_now("Достигнут лимит — что это значит?")) is None   # the user's own words


@pytest.mark.parametrize(("notice", "reason"), [
    ("Please verify your age.", "age"),
    ("Недоступно в вашем регионе.", "region"),
    ("Bu kontent qoidalariga mos kelmaydi.", "content"),
    ("I can't edit photos of real people.", "people"),
    ("Please upload the image you want to change.", "no_picture"),
    ("What should the new background be?", "question"),
    ("I could not draw that.", "unknown"),
])
def test_refusal_log_contains_only_the_reason_code(caplog, notice, reason):
    from cluster.pool import _log_image_refusal

    marker = "private fixture text"
    _log_image_refusal("gemini", 9222, f"{notice} {marker}")
    assert caplog.messages[-1] == f"image refused model=gemini port=9222 reason={reason}"



# --- 2026-12-06: an account that times out on every picture costs each user ~3 minutes --------------

class _Stuck(_Refusing):
    async def execute_prompt(self, prompt, timeout, **kw):
        self.total_requests += 1
        raise asyncio.TimeoutError()


class _Empty(_Refusing):
    async def execute_prompt(self, prompt, timeout, **kw):
        self.total_requests += 1
        return "", []


def test_an_account_that_keeps_failing_pictures_is_picked_last(queue_cfg):
    stuck, drawer = _Stuck(9225), _Drawing(9222)
    bal = _bal(stuck, drawer)
    for _ in range(B.cfg.IMAGE_FAIL_STREAK):
        stuck.total_requests, stuck.cooldown_until = drawer.total_requests - 1, 0   # first in line again
        _text, _model, worker, images = _edit(bal)
        assert worker is drawer and images
    assert stuck.image_parked_until > time.time() + 1800
    stuck.cooldown_until = 0                                          # the usual 30 s timeout rest is over
    assert bal.pick_candidates("gemini", ["image_gen"])[0] is drawer
    assert stuck in bal.pick_candidates("gemini", ())                 # chat still goes to it


def test_an_empty_picture_counts_as_a_failure_and_a_drawn_one_resets_it(queue_cfg):
    empty, drawer = _Empty(9225), _Drawing(9222)
    bal = _bal(empty, drawer)
    empty.total_requests = -1
    _edit(bal)
    assert empty.image_fail_streak == 1
    ok = _Drawing(9225)
    ok.image_fail_streak = 1
    _edit(_bal(ok))
    assert ok.image_fail_streak == 0


def test_chat_failures_do_not_park_an_account_from_pictures(queue_cfg):
    stuck = _Stuck(9225)
    for _ in range(3):
        stuck.cooldown_until = 0
        with pytest.raises(Exception):
            asyncio.run(_bal(stuck).execute("hi", "gemini", timeout_per_worker=5))
    assert getattr(stuck, "image_parked_until", 0) == 0


class _Broken(_Refusing):
    async def execute_prompt(self, prompt, timeout, **kw):
        self.total_requests += 1
        raise RuntimeError("gemini: could not attach file")


def test_one_refusal_and_broken_accounts_is_a_failure_not_a_refusal(queue_cfg):
    # 2026-12-07: one account refused, the next could not attach the file; the client was told
    # "the model refused" and changed nothing. Only one account refused, so it is a failure.
    refuser, broken = _Refusing(9238), _Broken(9223)
    refuser.total_requests = -1     # picked first
    with pytest.raises(B.UpstreamFailed) as err:
        _edit(_bal(refuser, broken))
    assert err.value.status == 502
    assert refuser.total_requests == 0 and broken.total_requests >= 1


def test_a_refusal_after_a_broken_account_is_still_final_when_two_refuse(queue_cfg):
    broken, first, second = _Broken(9223), _Refusing(9238), _Refusing(9240)
    broken.total_requests, first.total_requests = -2, -1
    with pytest.raises(B.Refused):
        _edit(_bal(broken, first, second))
