"""A stream that fails before its first word still goes to the fallback (2026-12-08).

OR opened the stream for claude-haiku-5-5 at once, retried the dead provider (api.17.wtf) for
about two minutes inside it, then sent an error chunk. The headers were already out, so the
gateway passed the error on and never tried the model's backup row; Claude Desktop sat on
"Thinking" and then failed. Now OR/pool/external streams are held until the model's first output.
"""
import asyncio
import dataclasses
import json

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from app import capacity, gateway
from app.common import FALLBACK_SUFFIX

from .conftest import add_key, add_model, add_user, bearer


def _chunk(content=None, finish=None, **delta):
    if content is not None:
        delta["content"] = content
    return "data: " + json.dumps({"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "m",
                                  "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"


USAGE = "data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3}}) + "\n\n"
ERROR = 'data: {"error":{"message":"[502]: upstream 503 model_not_found","code":"upstream_error"}}\n\n'
GOOD = [_chunk(role="assistant"), _chunk("from-"), _chunk("backup"), _chunk(finish="stop"), USAGE, "data: [DONE]\n\n"]

PRIMARY = {
    # opened at once, retried inside, then an error: what OR did for claude-haiku-5-5
    "error_first": [": keepalive\n\n", _chunk(role="assistant"), ": keepalive\n\n", ERROR, "data: [DONE]\n\n"],
    "empty": [": keepalive\n\n", "data: [DONE]\n\n"],
    "words_then_error": [_chunk(role="assistant"), _chunk("half an answer"), ERROR, "data: [DONE]\n\n"],
    "fine": [_chunk(role="assistant"), _chunk("from-"), _chunk("primary"), _chunk(finish="stop"), USAGE,
             "data: [DONE]\n\n"],
    "reasoning_first": [_chunk(role="assistant"), _chunk(reasoning_content="thinking..."), _chunk("done"),
                        _chunk(finish="stop"), USAGE, "data: [DONE]\n\n"],
    # Claude 2026-12-19: 200, an end chunk and nothing to show (2-38 tokens of nothing)
    "empty_finish": [_chunk(role="assistant"), _chunk(""), _chunk(finish="stop"), USAGE, "data: [DONE]\n\n"],
    "tool_then_error": [_chunk(role="assistant"),
                        _chunk(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "read", "arguments": "{\"p"}}]),
                        ERROR, "data: [DONE]\n\n"],
}
BODIES: list = []


def _env(env, primary, backup="good"):
    calls = []
    BODIES.clear()
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        calls.append(body["model"])
        BODIES.append(body)
        lines = (GOOD if backup == "good" else PRIMARY[backup]) if body["model"].startswith("backup/") else PRIMARY[primary]

        async def gen():
            for line in lines:
                yield line
        return StreamingResponse(gen(), media_type="text/event-stream")

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_spill_model": "",
                 "fastpath_enabled": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "claude-x-zaxira", upstream="backup/claude-x", provider="omni", listed=0, price_in=1, price_out=1)
    add_model(env, "claude-x", upstream="claude-x", provider="omni")
    with env.db.tx() as c:
        c.execute("UPDATE models SET fallback_to='claude-x-zaxira' WHERE id='claude-x'")
    key, _ = add_key(env, add_user(env, balance_som=1000))
    return calls, key


def _stream(env, key):
    return env.client.post("/v1/chat/completions", headers=bearer(key),
                           json={"model": "claude-x", "stream": True,
                                 "messages": [{"role": "user", "content": "hello there"}]})


def _text(r):
    out = []
    for line in r.text.splitlines():
        if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
            obj = json.loads(line[5:])
            for ch in obj.get("choices") or []:
                out.append((ch.get("delta") or {}).get("content") or "")
    return "".join(out)


def _statuses(env):
    """{is the fallback's row: status}. A fallback row's id is the first one's plus the suffix
    (a random id may itself end in that letter, so the suffix alone is not enough)."""
    rows = env.db.all("SELECT request_id, status_code FROM usage_logs")
    ids = {r["request_id"] for r in rows}
    return {(r["request_id"].endswith(FALLBACK_SUFFIX) and r["request_id"][:-len(FALLBACK_SUFFIX)] in ids): r["status_code"]
            for r in rows}


def test_error_before_the_first_word_goes_to_the_backup(env):
    calls, key = _env(env, "error_first")
    r = _stream(env, key)
    assert r.status_code == 200
    assert _text(r) == "from-backup" and '"error"' not in r.text
    assert calls == ["claude-x", "backup/claude-x"]
    assert r.headers.get("x-fallback-model") == "reserve"
    assert _statuses(env) == {False: 502, True: 200}      # the failed try and the answer, each logged


CALL_ID_400 = ('data: {"error":{"message":"[400]: Invalid \'input[236].call_id\': empty string. Expected a string '
               'with minimum length 1, but got an empty string instead.","type":"invalid_request_error",'
               '"code":"bad_request"}}\n\n')
PLAN_LIMIT_400 = ('data: {"error":{"message":"[400]: The ChatGPT user has reached their Subscription Sharing usage '
                  'limit. Ask the user to try again after their usage limit resets or use an API key instead.",'
                  '"type":"invalid_request_error","code":"bad_request"}}\n\n')


def test_a_request_refused_for_what_it_sent_still_gets_the_backup_but_does_not_rest_the_route(env):
    # 2026-12-09: three such refusals of one Codex chat rested gpt-6.1-sol for everyone.
    PRIMARY["call_id_400"] = [": keepalive\n\n", CALL_ID_400, "data: [DONE]\n\n"]
    calls, key = _env(env, "call_id_400")
    for _ in range(capacity.ROUTE_SICK_FAILS + 1):
        r = _stream(env, key)
        assert _text(r) == "from-backup"
    assert calls[0] == "claude-x" and calls.count("claude-x") == capacity.ROUTE_SICK_FAILS + 1
    assert capacity.route_ready(env.app.state, {"id": "claude-x"})


def test_an_account_out_of_its_plan_rests_the_route(env):
    PRIMARY["plan_limit_400"] = [PLAN_LIMIT_400, "data: [DONE]\n\n"]
    calls, key = _env(env, "plan_limit_400")
    r = _stream(env, key)
    assert _text(r) == "from-backup" and calls == ["claude-x", "backup/claude-x"]
    assert not capacity.route_ready(env.app.state, {"id": "claude-x"})


def test_a_stream_that_ends_empty_goes_to_the_backup(env):
    calls, key = _env(env, "empty")
    r = _stream(env, key)
    assert _text(r) == "from-backup" and calls == ["claude-x", "backup/claude-x"]


def test_an_answer_that_ends_empty_goes_to_the_backup(env):
    calls, key = _env(env, "empty_finish")
    r = _stream(env, key)
    assert _text(r) == "from-backup" and calls == ["claude-x", "backup/claude-x"] and '"error"' not in r.text


def test_a_break_after_words_continues_on_the_stand_in(env):
    # The client keeps the half it has; the stand-in writes the rest in the same stream.
    calls, key = _env(env, "words_then_error")
    r = _stream(env, key)
    assert r.status_code == 200
    assert _text(r) == "half an answerfrom-backup" and '"error"' not in r.text
    assert calls == ["claude-x", "backup/claude-x"]
    tail = [m for m in BODIES[1]["messages"] if m["role"] in ("assistant", "user")][-2:]
    assert tail[0] == {"role": "assistant", "content": "half an answer"}
    assert tail[1]["content"] == gateway.RESUME_NOTE
    assert r.text.count("[DONE]") == 1


def test_a_break_inside_a_tool_call_is_passed_on(env):
    # The client already holds part of a tool call: it cannot be taken back, so no continuation.
    calls, key = _env(env, "tool_then_error")
    r = _stream(env, key)
    assert '"error"' in r.text and calls == ["claude-x"]


def test_if_the_stand_in_fails_too_the_original_error_reaches_the_client(env):
    calls, key = _env(env, "words_then_error", backup="error_first")
    r = _stream(env, key)
    assert _text(r) == "half an answer" and '"error"' in r.text and r.text.count("[DONE]") == 1
    assert calls == ["claude-x", "backup/claude-x"]


def test_claude_desktop_stream_is_continued_too(env):
    calls, key = _env(env, "words_then_error")
    r = env.client.post("/v1/messages", headers=bearer(key),
                        json={"model": "claude-x", "max_tokens": 50, "stream": True,
                              "messages": [{"role": "user", "content": "hello there"}]})
    text = "".join(json.loads(line[5:])["delta"].get("text", "") for line in r.text.splitlines()
                   if line.startswith("data:") and '"content_block_delta"' in line)
    assert text == "half an answerfrom-backup" and "event: error" not in r.text


def test_errors_about_the_answer_itself_are_not_continued():
    async def lines():
        yield _chunk("some text").encode()
        yield b'data: {"error":{"message":"too long","type":"server_error","code":"stream_too_long"}}\n\n'
        yield b"data: [DONE]\n\n"

    async def resume(_):
        raise AssertionError("must not resume")
        yield b""                                          # pragma: no cover

    async def collect():
        return [c async for c in gateway._resumable(lines(), resume)]
    out = asyncio.run(collect())
    assert any(b"stream_too_long" in c for c in out)


def test_a_good_stream_reaches_the_client_whole(env):
    calls, key = _env(env, "fine")
    r = _stream(env, key)
    assert _text(r) == "from-primary" and calls == ["claude-x"]
    assert '"role": "assistant"' in r.text or '"role":"assistant"' in r.text   # the held chunks are replayed
    assert _statuses(env) == {False: 200}


def test_reasoning_counts_as_the_first_output(env):
    calls, key = _env(env, "reasoning_first")
    r = _stream(env, key)
    assert _text(r) == "done" and calls == ["claude-x"]


def test_past_the_wait_the_stream_goes_out_as_before(env, monkeypatch):
    monkeypatch.setattr(env.app.state, "config", dataclasses.replace(env.app.state.config, first_output_wait=0))
    calls, key = _env(env, "error_first")
    r = _stream(env, key)
    assert '"error"' in r.text and calls == ["claude-x"]


def test_claude_desktop_messages_stream_gets_the_backup(env):
    calls, key = _env(env, "error_first")
    r = env.client.post("/v1/messages", headers=bearer(key),
                        json={"model": "claude-x", "max_tokens": 50, "stream": True,
                              "messages": [{"role": "user", "content": "hello there"}]})
    assert r.status_code == 200
    assert "from-" in r.text and "backup" in r.text and "upstream" not in r.text
    assert calls == ["claude-x", "backup/claude-x"]
