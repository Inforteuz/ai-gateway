"""Pelican monitor (app/pelican.py): the flagships draw the same picture every hour."""
import asyncio
import json
import time
import types

import pytest

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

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
        if isinstance(a, int):
            return JSONResponse({"error": {"message": "no"}}, status_code=a)
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": a}, "finish_reason": "stop"}]}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    env.db.set_setting("omni_base_url", "http://front-tunnel:20128/v1")
    env.db.set_setting("omni_api_key", "omni-key")
    pelican._cache["data"] = None
    return seen


HOUR = pelican.INTERVAL
H0 = int(time.time()) // HOUR * HOUR - 50 * HOUR      # the start of an hour, in the past
CLOCK = [H0]


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    CLOCK[0] = H0
    monkeypatch.setattr(pelican, "time", types.SimpleNamespace(time=lambda: CLOCK[0], monotonic=time.monotonic))


def _draw(env, at=None):
    if at is not None:
        CLOCK[0] = at
    return asyncio.run(pelican.draw_once(env.app))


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
    _source(env, [PAGE, 503, "Sorry, no."])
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
    text = json.dumps(body)
    for hidden in ("chatgpt/", "omni", "upstream", "provider", "Sorry"):
        assert hidden not in text, hidden
    # The drawing itself comes in a sandbox; a failed one has no page.
    r = env.client.get(f"/portal/status/pelican/{runs[2]['id']}.html")
    assert r.status_code == 200 and "<svg" in r.text
    csp = r.headers["content-security-policy"]
    assert "sandbox allow-scripts" in csp and "default-src 'none'" in csp and "allow-same-origin" not in csp
    assert "x-frame-options" not in r.headers        # framed by the status page (see app/pelican.py)
    assert env.client.get("/portal/status/pelican").headers["x-frame-options"] == "DENY"
    assert env.client.get(f"/portal/status/pelican/{runs[0]['id']}.html").status_code == 404


def test_ten_drawings_are_kept_and_a_cut_off_one_is_closed(env, monkeypatch):
    monkeypatch.setattr(pelican, "DEFAULT_MODELS", ("grok-4.7",))
    add_model(env, "grok-4.7", upstream="grok-4.7", provider="omni")
    _source(env, [PAGE] * 12)
    for i in range(12):
        assert _draw(env, H0 + i * HOUR + 5) == "grok-4.7"
    assert env.db.scalar("SELECT count(*) FROM pelican_runs") == pelican.KEEP
    # A drawing left running by a restart is closed as interrupted, and the next hour's can start.
    with env.db.tx() as c:
        c.execute("INSERT INTO pelican_runs(model, ts) VALUES ('grok-4.7', ?)", (H0 + 12 * HOUR + 5,))
    _source(env, [PAGE])
    assert _draw(env, H0 + 13 * HOUR + 5) == "grok-4.7"
    assert env.db.scalar("SELECT count(*) FROM pelican_runs WHERE error='interrupted'") == 1
