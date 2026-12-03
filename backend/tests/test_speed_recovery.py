"""Bounded recovery keeps real failures distinct from page/session health."""
import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from cluster import pool, runmeta, settings as cfg
from cluster.adapters import gemini_adapter as ga
from .test_audit_regressions import cluster_client


def test_healthy_probe_clears_stale_send_failed_without_reload():
    # The probe checks the very input field "send_failed" could not type into (2026-11-20)
    w = pool.WorkerTab(19872, "recovery", "qwen", "ws://unused", object())
    w.last_error = "send_failed"
    w.consecutive_failures = 1
    w.apply_probe(True, "ok", reloaded=False)
    assert w.last_error is None and w.consecutive_failures == 0
    w.last_error = "send_failed"
    w.apply_probe(False, "no_chat_input")
    assert w.last_error == "send_failed"


@pytest.mark.parametrize("reloaded", [False, True])
def test_only_successful_reload_clears_stale_timeout(reloaded):
    w = pool.WorkerTab(19871, "recovery", "gemini", "ws://unused", object())
    w.last_error = "timeout"
    w.consecutive_failures = 2
    w.set_cooldown(30, reason="timeout")
    w.apply_probe(True, "ok", reloaded=reloaded)
    assert (w.last_error is None) is reloaded
    assert (w.cooldown_until == 0) is reloaded
    assert w.last_probe["ok"]


def test_failed_reload_and_quota_are_not_cleared():
    w = pool.WorkerTab(19872, "recovery", "gemini", "ws://unused", object())
    w.last_error = "timeout"
    w.apply_probe(False, "probe_failed:TimeoutError", reloaded=True)
    assert w.last_error == "timeout"
    w.last_error = "quota"
    w.set_cooldown(300, reason="quota:limit")
    w.apply_probe(True, "ok", reloaded=True)
    assert w.last_error == "quota" and w.cooldown_until > time.time()


def test_reload_keeps_an_account_block_from_a_sibling():
    a = pool.WorkerTab(19874, "first", "qwen", "ws://unused", object())
    b = pool.WorkerTab(19874, "second", "qwen", "ws://unused", object())
    a.last_error = "timeout"
    a.set_cooldown(30, reason="timeout")
    b.set_cooldown(300, reason="quota:limit")
    a.apply_probe(True, "ok", reloaded=True)
    assert a.last_error is None and a.cooldown_until > time.time()
    pool._ACCOUNT_BLOCKED.pop(a.account_key, None)


def test_worker_effort_is_cached_per_page_and_changes_are_applied():
    class Adapter:
        DEFAULT_EFFORT = "low"

        def __init__(self):
            self.calls = []

        async def set_effort(self, ws, effort):
            self.calls.append(effort)
            return effort or self.DEFAULT_EFFORT

    adapter = Adapter()
    w = pool.WorkerTab(19875, "effort-cache", "gemini", "ws://unused", adapter)

    async def run():
        assert await w._set_effort(None, None) == "low"
        assert await w._set_effort(None, None) == "low"
        assert await w._set_effort(None, "high") == "high"
        assert await w._set_effort(None, None) == "low"

    asyncio.run(run())
    assert adapter.calls == [None, "high", None]


def test_qwen_stops_after_first_confirmed_send(monkeypatch):
    """A confirmed Qwen send must not fall through to another send gesture."""
    from cluster.adapters import qwen_adapter as qa

    adapter = qa.QwenAdapter()
    events = []
    sent_checks = 0

    async def evaluate(ws, script, timeout=20):
        nonlocal sent_checks
        if "Object.getOwnPropertyDescriptor" in script:
            events.append("fill")
            return 5
        if "querySelectorAll('.qwen-chat-message-user').length" in script:
            if "users >" in script:
                sent_checks += 1
                return True  # Qwen accepted the first mouse-click gesture.
            return 0
        if ".chat-prompt-send-button" in script:
            events.append("locate")
            return {"x": 100, "y": 80}
        pytest.fail("an unexpected send gesture was attempted")

    async def click(ws, x, y):
        events.append(("click", x, y))

    async def unexpected(*args, **kwargs):
        pytest.fail("a fallback send gesture would submit the prompt twice")

    async def no_wait(_):
        return None

    monkeypatch.setattr(qa.cdp, "evaluate", evaluate)
    monkeypatch.setattr(qa.cdp, "click_at", click)
    monkeypatch.setattr(qa.cdp, "key", unexpected)
    monkeypatch.setattr(qa.cdp, "hover_click", unexpected)
    monkeypatch.setattr(qa.asyncio, "sleep", no_wait)

    assert asyncio.run(adapter.send_prompt(object(), "hello")) is True
    assert sent_checks == 1
    assert events == ["fill", "locate", ("click", 100, 80)]


def test_fast_default_effort_is_used_for_first_text_deadline(monkeypatch):
    from cluster.adapters import base_adapter as ba
    from .test_live_stream import _poll_adapter

    async def evaluate(ws, js, timeout=20):
        return {"answer": "", "generating": True}

    monkeypatch.setattr(ba.cdp, "evaluate", evaluate)
    monkeypatch.setattr(cfg, "POLL_INTERVAL", .01)
    monkeypatch.setattr(cfg, "POLL_FIRST_DELAY", .01)
    monkeypatch.setattr(cfg, "ANSWER_FIRST_TEXT_TIMEOUT", .06)

    async def run():
        runmeta.start(effective_effort="low")
        await _poll_adapter().poll_answer(None, "script", timeout=1, initial_delay=.01)

    with pytest.raises(asyncio.TimeoutError, match="fast-effort"):
        asyncio.run(run())


@pytest.mark.parametrize("challenge", [None, "slider"])
def test_gemini_redo_is_latest_response_scoped_and_confirmed(monkeypatch, challenge):
    events = []
    adapter = ga.GeminiAdapter()

    async def detect(ws):
        return challenge

    async def evaluate(ws, script, timeout):
        if '[role="menuitem"]' in script:
            events.append("menu")
            assert "longer" not in script.lower()
            return {"x": 15, "y": 40}
        assert "redo|retry" in script and "model-response" in script
        assert "pre, code" in script and "aria-disabled" in script
        events.append("locate")
        return {"x": 12, "y": 34}

    async def click(ws, x, y):
        events.append("click")

    async def wait(ws, script, timeout, interval):
        assert "stop|останов" in script
        events.append("confirmed")
        return True

    adapter.detect_challenge, adapter.wait_until = detect, wait
    monkeypatch.setattr(ga, "cdp", SimpleNamespace(evaluate=evaluate, click_at=click))
    assert asyncio.run(adapter.regenerate_response(None)) is (not challenge)
    assert events == ([] if challenge else ["locate", "click", "menu", "click", "confirmed"])


@pytest.mark.parametrize("first,committed,expected", [
    (None, False, "recovered"),
    ("Something went wrong. Please try again.", False, "recovered"),
    ("Я не могу помочь с этим запросом.", False, "Я не могу помочь с этим запросом."),
    ("42", False, "42"),
    (None, True, None),
])
def test_worker_retries_technical_failure_once_inside_original_budget(monkeypatch, first, committed, expected):
    attempts = []

    @asynccontextmanager
    async def connection():
        yield object()

    async def connect(open_timeout=5):
        return connection()

    async def yes(*args, **kwargs):
        return True

    async def no_op(*args, **kwargs):
        pass

    async def effort(ws, requested):
        return requested or "low"

    async def read(ws, timeout):
        attempts.append(("read", timeout))
        if len([x for x in attempts if x[0] == "read"]) == 1:
            if first is None:
                raise asyncio.TimeoutError("stuck")
            return first
        return "recovered"

    async def regenerate(ws):
        attempts.append(("regenerate", 0))
        return True

    adapter = SimpleNamespace(wait_for_input=no_op, select_variant=no_op, set_effort=effort,
        dismiss_overlays=no_op, clear_attachments=no_op, clear_composer_text=no_op,
        send_prompt=yes, read_response=read, regenerate_response=regenerate, detect_challenge=no_op)
    w = pool.WorkerTab(19873, "recovery", "gemini", "ws://unused", adapter)
    w.connect, w._reuse_clean_chat = connect, yes
    w._lookup_ws_url = lambda: w.ws_url

    async def run():
        meta = runmeta.start(stream_committed=committed)
        result = await w._run_once("test", 45)
        assert meta["effective_effort"] == "low"
        return result

    if expected is None:
        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(run())
    else:
        assert asyncio.run(run()) == (expected, [])
    retries = [x for x in attempts if x[0] == "regenerate"]
    assert len(retries) == int(expected == "recovered")
    assert all(0 < budget <= 45 for name, budget in attempts if name == "read")


@pytest.mark.parametrize("effort", ["low", "minimal", "none"])
def test_fast_effort_does_not_trigger_yaml_plan_or_second_generation(cluster_client, monkeypatch, effort):
    from cluster import settings as cfg
    monkeypatch.setattr(cfg, "REASONING_YAML", True)
    question = "Analyze the cause and compare the available solutions. " * 8
    response, bal = cluster_client(["A complete direct answer."], {"messages": [{"role": "user", "content": question}],
                                                               "reasoning_effort": effort})
    assert response.status_code == 200 and len(bal.prompts) == 1
    assert "[Javob tartibi" not in bal.prompts[0]


def test_configured_stand_in_runs_after_first_gemini_timeout(monkeypatch):
    from cluster import balancer as B
    from .test_audit_regressions import _Worker, _Pool
    order = []

    class Worker(_Worker):
        async def execute_prompt(self, prompt, timeout, **kwargs):
            order.append(self.browser_port)
            if self.model_name == "gemini":
                raise asyncio.TimeoutError()
            runmeta.get()["fallback"] = False  # Normal worker variant metadata.
            return "valid answer", []

    workers = [Worker("gemini") for _ in range(4)] + [Worker("deepseek")]
    for i, worker in enumerate(workers):
        worker.browser_port = 19880 + i
    monkeypatch.setattr(cfg, "SPILL_AFTER_FAILURES", 2)
    monkeypatch.setattr(cfg, "PREWARM_ENABLED", False)
    bal = B.ClusterBalancer(_Pool(workers))

    async def run():
        meta = runmeta.start()
        result = await bal.execute("test", "gemini", spill_to="deepseek", timeout_per_worker=3)
        assert meta["fallback"] is True
        return result

    assert asyncio.run(run())[1] == "deepseek"
    assert order == [19880, 19884]


def test_gemini_timeout_tries_next_account_if_stand_in_is_unavailable(monkeypatch):
    from cluster import balancer as B
    from .test_audit_regressions import _Worker, _Pool
    order = []

    class Worker(_Worker):
        async def execute_prompt(self, prompt, timeout, **kwargs):
            order.append(self.browser_port)
            if len(order) == 1:
                raise asyncio.TimeoutError()
            return "valid answer", []

    workers = [Worker("gemini") for _ in range(2)]
    for i, worker in enumerate(workers):
        worker.browser_port = 19900 + i
    monkeypatch.setattr(cfg, "SPILL_AFTER_FAILURES", 2)
    monkeypatch.setattr(cfg, "PREWARM_ENABLED", False)
    bal = B.ClusterBalancer(_Pool(workers))

    async def run():
        runmeta.start()
        return await bal.execute("test", "gemini", spill_to="deepseek", timeout_per_worker=3)

    assert asyncio.run(run())[1] == "gemini" and order == [19900, 19901]


def test_failure_spill_requires_configured_destination(monkeypatch):
    from cluster import balancer as B
    from .test_audit_regressions import _Worker, _Pool
    order = []

    class Worker(_Worker):
        async def execute_prompt(self, prompt, timeout, **kwargs):
            order.append(self.browser_port)
            if len(order) <= 2:
                raise asyncio.TimeoutError()
            return "valid answer", []

    workers = [Worker("gemini") for _ in range(3)]
    for i, worker in enumerate(workers):
        worker.browser_port = 19890 + i
    monkeypatch.setattr(cfg, "SPILL_AFTER_FAILURES", 2)
    monkeypatch.setattr(cfg, "PREWARM_ENABLED", False)
    bal = B.ClusterBalancer(_Pool(workers))

    async def run():
        runmeta.start()
        return await bal.execute("test", "gemini", timeout_per_worker=3)

    assert asyncio.run(run())[1] == "gemini" and order == [19890, 19891, 19892]


def test_qwen_brings_its_tab_forward_before_switching_model(monkeypatch):
    """2026-12-01: the hidden second Qwen tab of an instance ignored the model menu (~25 s lost
    per Fable request). The tab comes to the front before the menu opens, and only then."""
    from cluster.adapters import qwen_adapter as qa

    adapter = qa.QwenAdapter()
    events = []
    current = {"model": "Qwen3.7-Plus"}

    async def evaluate(ws, script, timeout=20):
        if script == adapter._IMAGE_MODE_JS:
            return False
        if script == adapter._CUR_MODEL_JS:
            return current["model"]
        if script == adapter._TRIGGER_JS:
            events.append("menu")
            return {"x": 10, "y": 10}
        if "wms-list__name-info" in script:
            return {"x": 20, "y": 40}
        pytest.fail("unexpected script")

    async def call(ws, method, params=None, timeout=20):
        events.append(method)
        return {}

    async def click(ws, x, y):
        if (x, y) == (20, 40):
            current["model"] = "Qwen4-Max"

    async def no_wait(_):
        return None

    monkeypatch.setattr(qa.cdp, "evaluate", evaluate)
    monkeypatch.setattr(qa.cdp, "call", call)
    monkeypatch.setattr(qa.cdp, "click_at", click)
    monkeypatch.setattr(qa.asyncio, "sleep", no_wait)
    monkeypatch.setattr(qa.runmeta, "get", lambda: {})

    assert asyncio.run(adapter.select_variant(object(), "Qwen4-Max")) == "Qwen4-Max"
    assert events[:2] == ["Page.bringToFront", "menu"]

    events.clear()
    assert asyncio.run(adapter.select_variant(object(), "Qwen4-Max")) == "Qwen4-Max"
    assert events == []                      # already selected: no focus change, no menu


def test_a_page_without_an_effort_menu_still_gets_the_first_text_limit():
    # 2026-12-03: the new Gemini page has no effort menu; set_effort returned None and the
    # poll waited 60 s on a tab that showed only the stop button.
    from cluster.pool import effective_effort
    assert effective_effort(ga.GeminiAdapter(), None, None) == "low"
    assert effective_effort(ga.GeminiAdapter(), None, "high") == "high"
    assert effective_effort(ga.GeminiAdapter(), "medium", None) == "medium"
    assert effective_effort(object(), None, None) is None       # no default: unchanged


@pytest.mark.parametrize("want_images,sent", [(True, False), (False, True)])
def test_picture_limit_banner_is_read_before_the_prompt_is_sent(want_images, sent):
    # Prod 2026-12-02/03: limited Gemini accounts were only found after a ~50 s empty answer
    # each, and four of them used the whole 200 s deadline of an image edit.
    events = []

    @asynccontextmanager
    async def connection():
        yield object()

    async def connect(open_timeout=5):
        return connection()

    async def yes(*args, **kwargs):
        return True

    async def no_op(*args, **kwargs):
        pass

    async def send(ws, text):
        events.append("send")
        return True

    async def read(ws, timeout):
        return "done"

    async def notice(ws, timeout=4.0):
        return {"kind": "limit", "text": "Limit reached · Resets 08:40", "reset_at": int(time.time() + 3600)}

    adapter = SimpleNamespace(wait_for_input=no_op, select_variant=no_op, set_effort=no_op,
        dismiss_overlays=no_op, clear_attachments=no_op, clear_composer_text=no_op,
        send_prompt=send, read_response=read, detect_challenge=no_op, page_notice=notice,
        read_images=None)
    w = pool.WorkerTab(19874, "limit", "gemini", "ws://unused", adapter)
    pool._ACCOUNT_BLOCKED.pop(w.account_key, None)
    w.connect, w._reuse_clean_chat = connect, yes
    w._lookup_ws_url = lambda: w.ws_url

    async def run():
        runmeta.start()
        return await w._run_once("draw a cat", 45, want_images=want_images)

    if sent:
        asyncio.run(run())
        assert events == ["send"] and w.needs_attention is None
    else:
        with pytest.raises(RuntimeError, match="quota"):
            asyncio.run(run())
        assert events == [] and w.needs_attention == "quota" and not w.is_available()
    pool._ACCOUNT_BLOCKED.pop(w.account_key, None)
