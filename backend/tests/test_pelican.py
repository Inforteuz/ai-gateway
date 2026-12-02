"""Pelican monitor (app/pelican.py): the flagships draw the same tasks, each once per cycle."""
import asyncio
import json
import time
import types

import pytest

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app import pelican
from .conftest import add_model

PAGE = "<!DOCTYPE html><html><body><svg viewBox='0 0 10 10'><circle r='4'/></svg></body></html>"


def _source(env, answers):
    """A fake source answering each request with the next item of `answers` (text or HTTP status)."""
    seen = []
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        seen.append((request.headers.get("authorization"), body))
        a = answers.pop(0)
        if isinstance(a, tuple) and a[0] == "slow":     # ("slow", seconds, answer): a source that hangs
            await asyncio.sleep(a[1])
            a = a[2]
        if isinstance(a, int):
            return JSONResponse({"error": {"message": "no"}}, status_code=a)
        if isinstance(a, tuple):                      # ("sse", text): a streamed answer
            text = a[1]
            pieces = [text[i:i + 40] for i in range(0, len(text), 40)]

            def events():
                yield 'data: {"choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n'
                for piece in pieces:
                    yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": piece}}]}) + "\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(events(), media_type="text/event-stream")
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": a}, "finish_reason": "stop"}]}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    env.db.set_setting("omni_base_url", "http://front-tunnel:20128/v1")
    env.db.set_setting("omni_api_key", "omni-key")
    pelican._cache["data"] = None
    return seen


HOUR = pelican.INTERVAL
# The start of the previous drawing cycle (in the past), so a test never crosses into a new one
H0 = pelican.cycle_start(int(time.time())) - pelican.CYCLE
CLOCK = [H0]


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    CLOCK[0] = H0
    monkeypatch.setattr(pelican, "time", types.SimpleNamespace(time=lambda: CLOCK[0], monotonic=time.monotonic))


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(pelican, "RETRY_PAUSE", 0)


@pytest.fixture(autouse=True)
def _webchat_rows(env):
    """The real router sends these bare ids to a web chat, so tests say which rows those are."""
    with env.db.tx() as c:
        c.execute("""INSERT INTO settings(key, value) VALUES ('pelican_webchat', '')
                     ON CONFLICT (key) DO UPDATE SET value=excluded.value""")


def _draw(env, at=None, healthy=True):
    """One tick of the loop at `at`. With `healthy`, every checked row passed its hourly check
    a minute earlier (a drawing only goes to a channel that did)."""
    if at is not None:
        CLOCK[0] = at
    if healthy:
        with env.db.tx() as c:
            for r in c.execute("SELECT id FROM models WHERE provider IN ('omni', 'pool')").fetchall():
                c.execute("INSERT INTO model_probes(model, ts, ok, latency_ms) VALUES (?, ?, 1, 900)",
                          (r["id"], CLOCK[0] - 60))
    return asyncio.run(pelican.draw_once(env.app))


def _check(env, model_id, ok, at):
    with env.db.tx() as c:
        c.execute("INSERT INTO model_probes(model, ts, ok, latency_ms, error) VALUES (?, ?, ?, ?, ?)",
                  (model_id, at, int(ok), 900 if ok else None, None if ok else "HTTP 502"))


def test_extract_takes_the_page_out_of_the_answer():
    fenced = "Here you go:\n```html\n" + PAGE + "\n```\nEnjoy!"
    assert pelican.extract(fenced) == PAGE
    assert pelican.extract("<think>plan <svg></svg></think>" + PAGE + " trailing words") == PAGE
    assert pelican.extract("```svg\n<svg viewBox='0 0 1 1'><path/></svg>\n```") == "<svg viewBox='0 0 1 1'><path/></svg>"
    assert pelican.extract("I cannot draw today.") is None
    assert pelican.extract("<html><body>no picture</body></html>") is None


def test_only_listed_flagships_draw_in_their_slot_of_the_hour(env, monkeypatch):
    seen = _source(env, ["```html\n" + PAGE + "\n```", PAGE, PAGE])
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("claude-opus-5-5", "gpt-6.2-astra", "sable-3.5", "hidden-one"))
    add_model(env, "claude-opus-5-5", upstream="claude-opus-5-5", provider="omni")
    add_model(env, "gpt-6.2-astra", upstream="gpt-6.2-astra", provider="omni")
    add_model(env, "sable-3.5", upstream="gemini", provider="cluster")          # web chat: never drawn
    add_model(env, "hidden-one", upstream="x", provider="omni", listed=0)
    assert _draw(env, H0 + 10) == "claude-opus-5-5"
    # The hour is shared out: the second model's slot is half an hour in.
    assert _draw(env, H0 + 600) is None
    assert _draw(env, H0 + HOUR // 2) == "gpt-6.2-astra"
    assert _draw(env, H0 + HOUR - 1) is None
    # Next hour, next task: both models answer the same one.
    assert _draw(env, H0 + HOUR + 5) == "claude-opus-5-5"
    asked = [b["messages"][0]["content"] for _, b in seen]
    assert [b["model"] for _, b in seen] == ["claude-opus-5-5", "gpt-6.2-astra", "claude-opus-5-5"]
    assert asked[0] == asked[1] == pelican.PROMPT_BY_KEY[pelican.prompt_for(H0)[0]][1]
    assert asked[2] == pelican.PROMPT_BY_KEY[pelican.prompt_for(H0 + HOUR)[0]][1] != asked[0]
    assert seen[0][0] == "Bearer omni-key" and "SVG animation" in asked[0]
    assert all(b["stream"] is True for _, b in seen)


def test_ten_tasks_take_turns_and_one_is_the_growing_tree():
    keys = [pelican.prompt_for(H0 + i * HOUR)[0] for i in range(20)]
    assert len(set(keys)) == 10 and keys[:10] == keys[10:]
    assert pelican.PROMPTS[0][0] == "pelican" and "tree growing" in pelican.PROMPT_BY_KEY["tree"][1]
    assert "fruit" in pelican.PROMPT_BY_KEY["tree"][1]


def test_nothing_is_drawn_while_the_source_is_not_set_up(env, monkeypatch):
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("grok-4.7",))
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    assert _draw(env, H0 + 5) is None
    assert env.db.scalar("SELECT count(*) FROM pelican_runs") == 0


def test_the_page_shows_drawings_and_failures_without_the_source(env, monkeypatch):
    # A quick error is asked once more as it was; an answer without a page, more strictly.
    _source(env, [PAGE, 503, 503, "Sorry, no.", "Still no."])
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("gpt-6.2-sol",))
    add_model(env, "gpt-6.2-sol", upstream="chatgpt/gpt-6.2-sol", provider="omni", display="GPT-6.2 Sol")
    with env.db.tx() as c:
        c.execute("UPDATE models SET family='gpt' WHERE id='gpt-6.2-sol'")
    for i in range(3):
        assert _draw(env, H0 + i * HOUR + 5) == "gpt-6.2-sol"
    pelican._cache["data"] = None
    body = env.client.get("/portal/status/pelican").json()
    assert body["interval"] == 3600 and len(body["prompts"]) == 10
    assert body["current"] == pelican.prompt_for(H0 + 2 * HOUR)[0]
    (group,) = body["groups"]
    (m,) = group["models"]
    assert group["family"] == "gpt" and m["display_name"] == "GPT-6.2 Sol" and m["state"] == "fail"
    runs = m["runs"]
    assert [(r["ok"], r["error"], r["status"]) for r in runs] == [
        (False, "no_html", None), (False, "http", "503"), (True, None, None)]
    assert [r["prompt"] for r in runs] == [pelican.prompt_for(H0 + i * HOUR)[0] for i in (2, 1, 0)]
    # The tasks that did not come out show the model's last good drawing (owner's call 2026-12-03).
    assert runs[0]["shown"] == runs[1]["shown"] == {
        "id": runs[2]["id"], "ts": runs[2]["ts"], "prompt": runs[2]["prompt"], "duration_ms": runs[2]["duration_ms"]}
    assert "shown" not in runs[2]
    text = json.dumps(body)
    for hidden in ("chatgpt/", "omni", "upstream", "provider", "Sorry", "channel", "via"):
        assert hidden not in text, hidden
    # The drawing itself comes in a sandbox; a failed one has no page.
    r = env.client.get(f"/portal/status/pelican/{runs[2]['id']}.html")
    assert r.status_code == 200 and "<svg" in r.text
    csp = r.headers["content-security-policy"]
    assert "sandbox allow-scripts" in csp and "default-src 'none'" in csp and "allow-same-origin" not in csp
    assert "x-frame-options" not in r.headers        # framed by the status page (see app/pelican.py)
    assert env.client.get("/portal/status/pelican").headers["x-frame-options"] == "DENY"
    assert env.client.get(f"/portal/status/pelican/{runs[0]['id']}.html").status_code == 404


def test_each_task_is_drawn_once_a_cycle_and_kept(env, monkeypatch):
    # 2026-12-02 (owner's call, to cut the cost): ten drawings per model in three days, not one an hour.
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("grok-4.7",))
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    seen = _source(env, [PAGE] * 10)
    for i in range(10):
        assert _draw(env, H0 + i * HOUR + 5) == "grok-4.7"
    for i in range(10, 20):                          # every task has its drawing: nothing more this cycle
        assert _draw(env, H0 + i * HOUR + 5) is None
    assert len(seen) == 10 and env.db.scalar("SELECT count(*) FROM pelican_runs") == 10
    pelican._cache["data"] = None
    (m,) = env.client.get("/portal/status/pelican").json()["groups"][0]["models"]
    assert m["done"] == 10 and len(m["runs"]) == 10 and all(r["ok"] for r in m["runs"])
    assert m["next_at"] == H0 + pelican.CYCLE                 # the next cycle
    # The next cycle draws everything again; the old drawings give way to the new ones.
    nxt = H0 + pelican.CYCLE
    _source(env, [PAGE] * 10)
    for i in range(10):
        assert _draw(env, nxt + i * HOUR + 5) == "grok-4.7"
    pelican._cache["data"] = None
    (m,) = env.client.get("/portal/status/pelican").json()["groups"][0]["models"]
    assert all(r["ts"] >= nxt for r in m["runs"]) and len(m["runs"]) == 10


def test_a_failed_task_is_tried_again_when_its_turn_comes(env, monkeypatch):
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("grok-4.7",))
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    _source(env, [502, 502] + [PAGE] * 9 + [PAGE])
    for i in range(10):
        assert _draw(env, H0 + i * HOUR + 5) == "grok-4.7"
    pelican._cache["data"] = None
    (m,) = env.client.get("/portal/status/pelican").json()["groups"][0]["models"]
    assert m["done"] == 9 and m["next_at"] == H0 + 10 * HOUR          # the failed task's next turn
    assert _draw(env, H0 + 10 * HOUR + 5) == "grok-4.7"                # same task as hour 0
    assert _draw(env, H0 + 11 * HOUR + 5) is None
    pelican._cache["data"] = None
    (m,) = env.client.get("/portal/status/pelican").json()["groups"][0]["models"]
    assert m["done"] == 10 and all(r["ok"] for r in m["runs"])


def test_a_cut_off_drawing_is_closed(env, monkeypatch):
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("grok-4.7",))
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    # A drawing left running by a restart is closed as interrupted, and the next hour's can start.
    with env.db.tx() as c:
        c.execute("INSERT INTO pelican_runs(model, ts) VALUES ('grok-4.7', ?)", (H0 + 5,))
    _source(env, [PAGE])
    assert _draw(env, H0 + HOUR + 5) == "grok-4.7"
    assert env.db.scalar("SELECT count(*) FROM pelican_runs WHERE error='interrupted'") == 1


def test_a_streamed_answer_and_a_second_stricter_ask(env, monkeypatch):
    # 2026-11-30: one model answered with its plan only ("I'll build ..."), and a long answer
    # sent in one piece was cut off by the source's idle timeout: the answer is now streamed.
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("grok-4.7",))
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    seen = _source(env, [("sse", "I'll build a self-contained page."), ("sse", "```html\n" + PAGE + "\n```")])
    assert _draw(env, H0 + 5) == "grok-4.7"
    asked = [b["messages"][0]["content"] for _, b in seen]
    assert len(asked) == 2 and asked[1] == asked[0] + pelican.STRICT
    (run,) = env.db.all("SELECT ok, html, via FROM pelican_runs")
    assert run["ok"] == 1 and run["html"] == PAGE and run["via"] == 0


def test_a_channel_that_cannot_draw_passes_the_task_to_its_reserve(env, monkeypatch):
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("gemini-4-hydrogen",))
    add_model(env, "gemini-4-hydrogen", upstream="gemini-4-hydrogen", provider="omni", display="Gemini 4 Hydrogen")
    add_model(env, "gemini-eski-zaxira", upstream="gemini-3-flash-preview", provider="omni", listed=0)
    add_model(env, "reserve-zaxira", upstream="qwen", provider="external", listed=0)
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='gemini-eski-zaxira' WHERE id='gemini-4-hydrogen'")
        c.execute("UPDATE models SET fallback_to='reserve-zaxira' WHERE id='gemini-eski-zaxira'")
    seen = _source(env, [403, 403, PAGE])
    assert _draw(env, H0 + 5) == "gemini-4-hydrogen"
    # A refused request is asked once more as it was, never more strictly: then the next channel.
    assert [b["model"] for _, b in seen] == ["gemini-4-hydrogen", "gemini-4-hydrogen", "gemini-3-flash-preview"]
    body = env.client.get("/portal/status/pelican").json()
    (run,) = body["groups"][0]["models"][0]["runs"]
    # Shown under the model's name; which channel drew it is for the admin only.
    assert run["ok"] is True and "channel" not in run
    assert env.db.scalar("SELECT via FROM pelican_runs WHERE ok=1") == 1
    # Both checked channels failing: the unchecked last reserve never draws.
    _source(env, [502] * 4)
    assert _draw(env, H0 + HOUR + 5) == "gemini-4-hydrogen"
    assert env.db.scalar("SELECT count(*) FROM pelican_runs WHERE ok=0") == 1
    for hidden in ("zaxira", "qwen", "gemini-3-flash"):
        assert hidden not in json.dumps(env.client.get("/portal/status/pelican").json()), hidden


def test_an_unhealthy_model_skips_its_hour_and_keeps_its_last_drawing(env, monkeypatch):
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("deepseek-v4-pro",))
    add_model(env, "deepseek-v4-pro", upstream="deepseek-v4-pro", provider="omni", display="DeepSeek V4 Pro")
    _source(env, [PAGE] + [502] * 22)
    assert _draw(env, H0 + 5) == "deepseek-v4-pro"
    for i in range(1, 13):                      # failed hours; hour 10 is the drawn task's turn again
        assert _draw(env, H0 + i * HOUR + 5) == (None if i == 10 else "deepseek-v4-pro")
    good = env.db.scalar("SELECT id FROM pelican_runs WHERE ok=1")
    assert good and env.db.scalar("SELECT count(*) FROM pelican_runs") == pelican.KEEP + 1
    # The hourly check failed: no request goes out, the hour is marked as skipped.
    seen = _source(env, [PAGE])
    _check(env, "deepseek-v4-pro", False, H0 + 13 * HOUR)
    assert _draw(env, H0 + 13 * HOUR + 5, healthy=False) is None and not seen
    assert _draw(env, H0 + 13 * HOUR + 600, healthy=False) is None      # once per hour
    assert env.db.scalar("SELECT count(*) FROM pelican_runs WHERE error='paused'") == 1
    pelican._cache["data"] = None
    (m,) = env.client.get("/portal/status/pelican").json()["groups"][0]["models"]
    assert m["state"] == "paused" and m["paused_at"] == H0 + 13 * HOUR + 5
    assert m["last_at"] == H0 + 12 * HOUR + 5 and m["next_at"] == H0 + 14 * HOUR
    # One card per task: the good drawing stays among the failed tries of the other tasks.
    assert len(m["runs"]) == pelican.KEEP and m["saved"] is None
    assert [r["id"] for r in m["runs"] if r["ok"]] == [good]
    assert all(r["error"] == "http" for r in m["runs"] if not r["ok"])
    # Mostly failing over the last day is just as unhealthy, even after one good check.
    for k in range(1, 41):
        _check(env, "deepseek-v4-pro", False, H0 + 14 * HOUR - k * 600)
    _check(env, "deepseek-v4-pro", True, H0 + 14 * HOUR)
    assert _draw(env, H0 + 14 * HOUR + 5, healthy=False) is None and not seen
    assert env.db.scalar("SELECT count(*) FROM pelican_runs WHERE error='paused'") == 1   # the last one only


def test_a_web_chat_row_is_never_asked_and_its_reserve_draws(env, monkeypatch):
    # 2026-11-30 00:40 UTC: a drawing went to the DeepSeek web chat, the stream died and the
    # source retried on every account, locking all three. Such rows are never asked; since
    # 2026-12-03 (owner's call) the model's other channels draw for it.
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("deepseek-v4-pro", "deepseek-v4-flash", "grok-4.7"))
    add_model(env, "deepseek-v4-pro", upstream="deepseek-web/deepseek-v4-pro", provider="omni", display="DeepSeek V4 Pro")
    add_model(env, "deepseek-v4-flash", upstream="deepseek-v4-flash", provider="omni")   # API row: may draw
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    with env.db.tx() as c:
        c.execute("INSERT INTO pelican_runs(model, ts, prompt, ok, duration_ms, html) VALUES ('deepseek-v4-pro', ?, 'city', 1, 900, ?)",
                  (H0 - HOUR, PAGE))
    seen = _source(env, [PAGE, PAGE, PAGE])
    assert _draw(env, H0 + 5) is None                          # web chat only: nothing goes out
    assert env.db.scalar("SELECT count(*) FROM pelican_runs WHERE ok=0") == 0
    assert _draw(env, H0 + HOUR // 3 + 5) == "deepseek-v4-flash"   # its own slot: the API row draws
    assert [b["model"] for _, b in seen] == ["deepseek-v4-flash"]
    body = env.client.get("/portal/status/pelican").json()
    cards = {m["id"]: m for g in body["groups"] for m in g["models"]}
    assert cards["deepseek-v4-pro"]["state"] == "webchat" and cards["deepseek-v4-pro"]["next_at"] is None
    assert cards["deepseek-v4-pro"]["saved"]["ts"] == H0 - HOUR
    # With a reserve on its chain the model draws again: the reserve answers, the web chat is skipped.
    add_model(env, "deepseek-eski-zaxira", upstream="kiro/deepseek-3.2", provider="omni", listed=0)
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='deepseek-eski-zaxira' WHERE id='deepseek-v4-pro'")
    assert _draw(env, H0 + HOUR + 5) == "deepseek-v4-pro"
    assert [b["model"] for _, b in seen[1:]] == ["kiro/deepseek-3.2"]
    pelican._cache["data"] = None
    body = env.client.get("/portal/status/pelican").json()
    card = {m["id"]: m for g in body["groups"] for m in g["models"]}["deepseek-v4-pro"]
    assert card["state"] == "ok" and card["runs"][0]["ok"] and card["next_at"]
    assert "kiro" not in json.dumps(body) and "zaxira" not in json.dumps(body)
    # A web-chat row as a reserve is passed over too.
    with env.db.tx() as c:
        c.execute("UPDATE models SET upstream_name='kiro/deepseek-3.2', fallback_to='grok-4.7' WHERE id='deepseek-v4-flash'")
        c.execute("UPDATE models SET upstream_name='deepseek-web/x' WHERE id='grok-4.7'")
    seen = _source(env, [PAGE])
    _check(env, "deepseek-v4-flash", False, H0 + HOUR)        # its own row is unwell...
    _check(env, "grok-4.7", True, H0 + HOUR)                  # ...and the only healthy reserve is a web chat
    assert _draw(env, H0 + HOUR + HOUR // 3 + 5, healthy=False) is None and not seen


def test_a_bare_web_chat_id_never_draws(env, monkeypatch):
    # The router sends `deepseek-v4-pro` to the DeepSeek web chat although its upstream column
    # is bare; the row is named in the setting (or in WEB_CHAT_MODELS without one).
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("deepseek-v4-pro",))
    add_model(env, "deepseek-v4-pro", upstream="deepseek-v4-pro", provider="omni")
    with env.db.tx() as c:
        c.execute("UPDATE settings SET value='deepseek-v4-pro' WHERE key='pelican_webchat'")
    seen = _source(env, [PAGE])
    assert _draw(env, H0 + 5) is None and not seen
    body = env.client.get("/portal/status/pelican").json()
    (m,) = body["groups"][0]["models"]
    assert m["state"] == "webchat" and m["next_at"] is None
    # Without a setting the known web-chat rows are used.
    with env.db.tx() as c:
        c.execute("DELETE FROM settings WHERE key='pelican_webchat'")
    pelican._cache["data"] = None
    assert env.client.get("/portal/status/pelican").json()["groups"][0]["models"][0]["state"] == "webchat"
    assert _draw(env, H0 + HOUR + 5) is None and not seen


def test_a_slow_channel_passes_the_task_on_within_the_budget(env, monkeypatch):
    # 2-dek 20:53: one drawing waited 15 minutes and still timed out. A try has its own limit,
    # a slow channel hands the task to the next one, and the whole drawing has a budget.
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("grok-4.7",))
    monkeypatch.setattr(pelican, "TIMEOUT", 0.3)
    monkeypatch.setattr(pelican, "MIN_TRY", 0.05)
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    add_model(env, "grok-4.7-zaxira", upstream="grok-cli/grok-4.7", provider="omni", listed=0)
    add_model(env, "grok-eski-zaxira", upstream="pollinations/grok-large", provider="omni", listed=0)
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='grok-4.7-zaxira' WHERE id='grok-4.7'")
        c.execute("UPDATE models SET fallback_to='grok-eski-zaxira' WHERE id='grok-4.7-zaxira'")
    seen = _source(env, [("slow", 2, PAGE), PAGE])
    started = time.monotonic()
    assert _draw(env, H0 + 5) == "grok-4.7"
    assert time.monotonic() - started < 1.5
    # A timed-out try is not repeated on the same channel: the reserve gets the task at once.
    assert [b["model"] for _, b in seen] == ["grok-4.7", "grok-cli/grok-4.7"]
    (run,) = env.db.all("SELECT ok, via FROM pelican_runs")
    assert run["ok"] == 1 and run["via"] == 1
    # Every channel hanging: the budget ends the drawing, not each channel's full limit.
    monkeypatch.setattr(pelican, "BUDGET", 0.5)
    seen = _source(env, [("slow", 2, PAGE)] * 3)
    started = time.monotonic()
    assert _draw(env, H0 + HOUR + 5) == "grok-4.7"
    assert time.monotonic() - started < 1.5 and len(seen) == 2
    assert env.db.scalar("SELECT error FROM pelican_runs WHERE ok=0") == "timeout"


def test_a_drawing_cut_off_by_a_restart_is_drawn_again_the_same_hour(env, monkeypatch):
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("gpt-6.2-sol",))
    add_model(env, "gpt-6.2-sol", upstream="gpt-6.2-sol", provider="omni")
    with env.db.tx() as c:
        c.execute("INSERT INTO pelican_runs(model, ts, prompt) VALUES ('gpt-6.2-sol', ?, ?)",
                  (H0 + 5, pelican.prompt_for(H0)[0]))
    seen = _source(env, [PAGE])
    assert _draw(env, H0 + 60) is None                        # still running elsewhere
    assert _draw(env, H0 + 5 + pelican.STALE + 10) == "gpt-6.2-sol"
    assert len(seen) == 1
    rows = env.db.all("SELECT ok, error FROM pelican_runs ORDER BY id")
    assert [(r["ok"], r["error"]) for r in rows] == [(0, "interrupted"), (1, None)]


def test_a_task_never_drawn_has_no_stand_in(env, monkeypatch):
    # Nothing is made up: with no good drawing at all the card says that it failed.
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("grok-4.7",))
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    _source(env, [502, 502])
    assert _draw(env, H0 + 5) == "grok-4.7"
    (m,) = env.client.get("/portal/status/pelican").json()["groups"][0]["models"]
    (run,) = m["runs"]
    assert run["ok"] is False and "shown" not in run
