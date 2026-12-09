"""Cache writes left out of prompt_tokens are billed (2026-12-09).

OmniRoute's claude/ routes report cache reads inside prompt_tokens but cache writes beside it:
a 7 170-token prompt came back as prompt_tokens 12 + cache_write_tokens 7 158 and was billed as
12 tokens. Providers that count writes inside prompt_tokens (OpenAI style) are billed as before.
"""
import json

import pytest

from app import gateway
from .test_protocols import _events, _upstream

EXCLUDED = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16,
            "prompt_tokens_details": {"cache_write_tokens": 7158}}
INCLUDED = {"prompt_tokens": 7170, "completion_tokens": 4, "total_tokens": 7174,
            "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 7158}}


def _reply(usage):
    return {"id": "chatcmpl-1", "choices": [{"index": 0, "finish_reason": "stop",
                                             "message": {"role": "assistant", "content": "ok"}}], "usage": usage}


def _stream(usage):
    return ['data: {"id":"c1","choices":[{"index":0,"delta":{"role":"assistant","content":"ok"}}]}\n\n',
            'data: {"id":"c1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n',
            "data: " + json.dumps({"id": "c1", "choices": [], "usage": usage}) + "\n\n", "data: [DONE]\n\n"]


def _billed(env):
    return env.db.one("SELECT prompt_tokens, completion_tokens FROM usage_logs ORDER BY id DESC LIMIT 1")


@pytest.mark.parametrize("usage, billed", [
    ({"prompt_tokens": 12, "completion_tokens": 4, "prompt_tokens_details": {"cache_write_tokens": 7158}}, 7170),
    ({"prompt_tokens": 12, "completion_tokens": 4, "cache_creation_input_tokens": 7158}, 7170),
    # reads inside prompt_tokens, writes beside it (a warm prefix plus a new tail)
    ({"prompt_tokens": 7200, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 7158, "cache_write_tokens": 900}}, 8100),
    # OpenAI style: writes are part of prompt_tokens
    ({"prompt_tokens": 7170, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 7158}}, 7170),
    ({"prompt_tokens": 7170, "completion_tokens": 4}, 7170),
])
def test_billed_prompt_counts_cache_writes_once(usage, billed):
    assert gateway.usage_of({"usage": usage}) == (billed, 4)


def test_chat_bills_and_shows_cache_writes(env):
    _, key = _upstream(env, reply=_reply(EXCLUDED))
    r = env.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                        json={"model": "agent-model", "messages": [{"role": "user", "content": "x" * 20000}]})
    assert r.status_code == 200
    usage = r.json()["usage"]
    assert (usage["prompt_tokens"], usage["total_tokens"], usage["prompt_tokens_details"]["cache_write_tokens"]) == (7170, 7174, 7158)
    assert tuple(_billed(env)) == (7170, 4)


def test_stream_bills_cache_writes(env):
    _, key = _upstream(env, stream=_stream(EXCLUDED))
    r = env.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={
        "model": "agent-model", "stream": True, "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "x" * 20000}]})
    shown = [json.loads(line[6:])["usage"] for line in r.text.splitlines() if line.startswith("data: {") and '"usage"' in line]
    assert shown[-1]["prompt_tokens"] == 7170
    assert tuple(_billed(env)) == (7170, 4)


def test_openai_style_writes_are_not_counted_twice(env):
    _, key = _upstream(env, reply=_reply(INCLUDED))
    r = env.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                        json={"model": "agent-model", "messages": [{"role": "user", "content": "x" * 20000}]})
    assert r.json()["usage"]["prompt_tokens"] == 7170 and tuple(_billed(env)) == (7170, 4)


def test_claude_code_sees_the_write_as_cache_creation(env):
    _, key = _upstream(env, stream=_stream(EXCLUDED))
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json={
        "model": "agent-model", "max_tokens": 100, "stream": True, "messages": [{"role": "user", "content": "x" * 20000}]})
    usage = [d["usage"] for k, d in _events(r.text) if k == "message_delta"][-1]
    assert (usage["input_tokens"], usage["cache_creation_input_tokens"]) == (12, 7158)


def test_codex_sees_the_whole_prompt(env):
    _, key = _upstream(env, stream=_stream(EXCLUDED))
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"}, json={
        "model": "agent-model", "stream": True,
        "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "x" * 20000}]}]})
    done = [d["response"] for k, d in _events(r.text) if k == "response.completed"][0]
    assert done["usage"]["input_tokens"] == 7170 and done["usage"]["input_tokens_details"]["cache_write_tokens"] == 7158
