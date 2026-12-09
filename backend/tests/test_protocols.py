"""Anthropic Messages (/v1/messages) and OpenAI Responses (/v1/responses) on the chat pipeline.

Claude Code / Claude Desktop speak Messages, Codex speaks Responses (2026-11-12). The
payloads below follow what those clients send: big system prompts, tool definitions,
tool results in the next turn, streaming always on for Codex.
"""
import asyncio
import json
from dataclasses import replace

import pytest

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from app import protocols
from .conftest import add_key, add_model, add_user, bearer


def _sse_chunks(*deltas, finish="stop", usage=(120, 30)):
    out = ['data: {"id":"chatcmpl-abc","choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n']
    for d in deltas:
        out.append("data: " + json.dumps({"id": "chatcmpl-abc", "choices": [{"index": 0, "delta": d}]}) + "\n\n")
    out.append("data: " + json.dumps({"id": "chatcmpl-abc", "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}) + "\n\n")
    out.append("data: " + json.dumps({"id": "chatcmpl-abc", "choices": [],
                                      "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}}) + "\n\n")
    out.append("data: [DONE]\n\n")
    return out


def _upstream(env, *, reply=None, stream=None):
    seen = []
    fake = FastAPI()

    @fake.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        seen.append(body)
        if body.get("stream"):
            async def gen():
                for e in stream:
                    yield e
            return StreamingResponse(gen(), media_type="text/event-stream")
        return reply

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake), base_url="http://gemini-pool")
    for k, v in {"pool_base_url": "http://gemini-pool:8088/v1", "pool_api_key": "pool-token", "pool_spill_model": ""}.items():
        env.db.set_setting(k, v)
    add_model(env, "agent-model", upstream="up-model", provider="pool")
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    return seen, key


def _events(text):
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.split("\n") if ": " in line and not line.startswith(":"))
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


TOOL_REPLY = {"id": "chatcmpl-1", "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
    "role": "assistant", "content": "Let me look.", "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "Read", "arguments": '{"file_path": "/a.py"}'}}]}}],
    "usage": {"prompt_tokens": 50, "completion_tokens": 9}}

CLAUDE_BODY = {
    "model": "agent-model", "max_tokens": 32000,
    "system": [{"type": "text", "text": "You are Claude Code.", "cache_control": {"type": "ephemeral"}}],
    "tools": [{"name": "Read", "description": "Read a file", "input_schema": {
        "type": "object", "properties": {"file_path": {"type": "string"}}, "required": ["file_path"]}}],
    "thinking": {"type": "enabled", "budget_tokens": 31999},
    "metadata": {"user_id": "u"},
    "messages": [
        {"role": "user", "content": [{"type": "text", "text": "open a.py"}]},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "hm", "signature": "sig"},
            {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": "/a.py"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "print(1)"}]},
            {"type": "text", "text": "and now?"}]},
    ],
}


# --- Anthropic Messages ------------------------------------------------------------------------------------------
def test_claude_payload_translates_to_chat():
    chat = protocols.anthropic_to_chat(CLAUDE_BODY)
    assert chat["messages"][0] == {"role": "system", "content": "You are Claude Code."}
    assistant = chat["messages"][2]
    assert assistant["tool_calls"][0]["id"] == "toolu_1" and json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"file_path": "/a.py"}
    # The tool result answers the call before the user's new text
    assert chat["messages"][3] == {"role": "tool", "tool_call_id": "toolu_1", "content": "print(1)"}
    assert chat["messages"][4] == {"role": "user", "content": "and now?"}
    assert chat["tools"][0]["function"]["parameters"]["required"] == ["file_path"]
    assert chat["reasoning_effort"] == "high" and chat["max_tokens"] == 32000


def test_messages_with_x_api_key_returns_tool_use(env):
    seen, key = _upstream(env, reply=TOOL_REPLY)
    r = env.client.post("/v1/messages", headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, json=CLAUDE_BODY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["type"] == "message" and body["model"] == "agent-model" and body["stop_reason"] == "tool_use"
    assert body["content"][0] == {"type": "text", "text": "Let me look."}
    assert body["content"][1]["type"] == "tool_use" and body["content"][1]["input"] == {"file_path": "/a.py"}
    assert body["usage"] == {"input_tokens": 50, "output_tokens": 9}
    assert seen[0]["model"] == "up-model" and seen[0]["tools"][0]["function"]["name"] == "Read"
    assert env.db.one("SELECT model, status_code FROM usage_logs")["status_code"] == 200


def test_messages_stream_has_the_anthropic_event_order(env):
    stream = _sse_chunks({"content": "Hi "}, {"content": "there"},
                         {"tool_calls": [{"index": 0, "id": "call_9", "type": "function", "function": {"name": "Read", "arguments": ""}}]},
                         {"tool_calls": [{"index": 0, "function": {"arguments": '{"file_path":'}}]},
                         {"tool_calls": [{"index": 0, "function": {"arguments": '"/b.py"}'}}]}, finish="tool_calls")
    _, key = _upstream(env, stream=stream)
    r = env.client.post("/v1/messages", headers={"Authorization": f"Bearer {key}"}, json={**CLAUDE_BODY, "stream": True})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = _events(r.text)
    names = [e[0] for e in ev]
    assert names[0] == "message_start" and names[-2:] == ["message_delta", "message_stop"]
    starts = [e[1]["content_block"] for e in ev if e[0] == "content_block_start"]
    assert starts[0]["type"] == "text" and starts[1] == {"type": "tool_use", "id": "call_9", "name": "Read", "input": {}}
    text = "".join(e[1]["delta"]["text"] for e in ev if e[0] == "content_block_delta" and e[1]["delta"]["type"] == "text_delta")
    args = "".join(e[1]["delta"]["partial_json"] for e in ev if e[0] == "content_block_delta" and e[1]["delta"]["type"] == "input_json_delta")
    assert text == "Hi there" and json.loads(args) == {"file_path": "/b.py"}
    assert names.count("content_block_stop") == 2
    final = ev[-2][1]
    assert final["delta"]["stop_reason"] == "tool_use" and final["usage"]["output_tokens"] == 30


def test_messages_errors_have_the_anthropic_shape(env):
    _, key = _upstream(env, reply=TOOL_REPLY)
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json={**CLAUDE_BODY, "model": "no-such-model"})
    assert r.status_code == 404 and r.json()["type"] == "error" and r.json()["error"]["type"] == "not_found_error"
    r = env.client.post("/v1/messages", headers={"x-api-key": "sk-wrong-wrong-wrong"}, json=CLAUDE_BODY)
    assert r.status_code == 401 and r.json()["error"]["type"] == "authentication_error"
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json={"model": "agent-model"})
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"


def test_count_tokens(env):
    _, key = _upstream(env, reply=TOOL_REPLY)
    r = env.client.post("/v1/messages/count_tokens", headers={"x-api-key": key}, json=CLAUDE_BODY)
    assert r.status_code == 200 and r.json()["input_tokens"] > 10


# --- OpenAI Responses (Codex) ------------------------------------------------------------------------------------
CODEX_BODY = {
    "model": "agent-model", "instructions": "You are Codex.", "stream": True, "store": False,
    "reasoning": {"effort": "medium", "summary": "auto"}, "include": ["reasoning.encrypted_content"],
    "tool_choice": "auto", "parallel_tool_calls": False,
    "tools": [
        {"type": "function", "name": "shell", "description": "Run a command", "strict": False,
         "parameters": {"type": "object", "properties": {"command": {"type": "array", "items": {"type": "string"}}}}},
        {"type": "custom", "name": "apply_patch", "description": "Apply a patch", "format": {"type": "grammar"}},
        {"type": "web_search"},
    ],
    "input": [
        {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "sandbox: workspace-write"}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "list files"}]},
        {"type": "reasoning", "summary": [], "encrypted_content": "xxx"},
        {"type": "function_call", "name": "shell", "arguments": '{"command":["ls"]}', "call_id": "call_a"},
        {"type": "function_call_output", "call_id": "call_a", "output": "a.py\nb.py"},
        {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch", "call_id": "call_b"},
        {"type": "custom_tool_call_output", "call_id": "call_b", "output": "Done"},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "thanks, now fix b.py"}]},
    ],
}


def test_codex_payload_translates_to_chat():
    chat, custom = protocols.responses_to_chat(CODEX_BODY)
    roles = [m["role"] for m in chat["messages"]]
    assert roles == ["system", "system", "user", "assistant", "tool", "assistant", "tool", "user"]
    assert chat["messages"][3]["tool_calls"][0]["function"]["arguments"] == '{"command":["ls"]}'
    assert json.loads(chat["messages"][5]["tool_calls"][0]["function"]["arguments"]) == {"input": "*** Begin Patch"}
    names = [t["function"]["name"] for t in chat["tools"]]
    assert names == ["shell", "apply_patch"] and custom == {"apply_patch"}
    assert chat["reasoning_effort"] == "medium" and chat["parallel_tool_calls"] is False


def test_codex_app_tool_result_without_call_id_becomes_user_text():
    # Codex desktop adds Companion Page snapshots as function_call_output with no call_id;
    # a tool message with tool_call_id "" made ChatGPT refuse the whole conversation.
    body = {**CODEX_BODY, "input": CODEX_BODY["input"][:2] + [
        {"type": "function_call_output", "id": "fco_1", "name": "codex_apps_open_page",
         "namespace": "agent", "output": '{"page_id":null}'},
        {"type": "function_call_output", "name": "codex_apps_selected_page_part_1_of_1",
         "output": [{"type": "input_text", "text": "Companion Page snapshot"}]},
    ] + CODEX_BODY["input"][2:]}
    chat, _ = protocols.responses_to_chat(body)
    roles = [m["role"] for m in chat["messages"]]
    assert roles == ["system", "system", "user", "user", "user", "assistant", "tool", "assistant", "tool", "user"]
    assert chat["messages"][3]["content"] == '[codex_apps_open_page result]\n{"page_id":null}'
    assert chat["messages"][4]["content"] == "[codex_apps_selected_page_part_1_of_1 result]\nCompanion Page snapshot"
    assert all(m["tool_call_id"] for m in chat["messages"] if m["role"] == "tool")


def test_previous_response_id_is_refused_clearly():
    try:
        protocols.responses_to_chat({**CODEX_BODY, "previous_response_id": "resp_1"})
    except protocols.BadRequest as exc:
        assert "previous_response_id" in str(exc)
    else:
        raise AssertionError("expected BadRequest")


def test_responses_stream_text_and_custom_tool(env):
    stream = _sse_chunks({"content": "Fixing."},
                         {"tool_calls": [{"index": 0, "id": "call_p", "type": "function", "function": {"name": "apply_patch", "arguments": '{"input":'}}]},
                         {"tool_calls": [{"index": 0, "function": {"arguments": ' "*** Begin Patch\\n*** End Patch"}'}}]},
                         {"tool_calls": [{"index": 1, "id": "call_s", "type": "function", "function": {"name": "shell", "arguments": '{"command":["pytest"]}'}}]},
                         finish="tool_calls")
    seen, key = _upstream(env, stream=stream)
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"}, json=CODEX_BODY)
    assert r.status_code == 200, r.text
    ev = _events(r.text)
    names = [e[0] for e in ev]
    assert names[:2] == ["response.created", "response.in_progress"] and names[-1] == "response.completed"
    assert [e[1]["sequence_number"] for e in ev] == list(range(1, len(ev) + 1))
    assert "".join(e[1]["delta"] for e in ev if e[0] == "response.output_text.delta") == "Fixing."
    done = [e[1]["item"] for e in ev if e[0] == "response.output_item.done"]
    assert done[0]["type"] == "message" and done[0]["content"][0]["text"] == "Fixing."
    assert done[1] == {**done[1], "type": "custom_tool_call", "name": "apply_patch", "call_id": "call_p",
                       "input": "*** Begin Patch\n*** End Patch"}
    assert done[2]["type"] == "function_call" and done[2]["arguments"] == '{"command":["pytest"]}'
    completed = ev[-1][1]["response"]
    assert completed["status"] == "completed" and len(completed["output"]) == 3
    assert completed["usage"]["input_tokens"] == 120 and completed["usage"]["output_tokens"] == 30
    assert seen[0]["stream"] is True and seen[0]["messages"][0]["role"] == "system"
    assert seen[0]["messages"][0]["content"].endswith("\n\nYou are Codex.")    # the brand line goes in front


def test_responses_non_stream(env):
    _, key = _upstream(env, reply=TOOL_REPLY)
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"},
                        json={"model": "agent-model", "input": "hello", "tools": CODEX_BODY["tools"]})
    assert r.status_code == 200, r.text
    out = r.json()["output"]
    assert out[0]["type"] == "message" and out[1]["type"] == "function_call" and out[1]["call_id"] == "call_1"


def test_mid_stream_error_becomes_response_failed(env):
    stream = ['data: {"choices":[{"index":0,"delta":{"content":"par"}}]}\n\n',
              'data: {"error":{"message":"The connection to the model was lost.","type":"server_error","code":"stream_interrupted"}}\n\n',
              "data: [DONE]\n\n"]
    _, key = _upstream(env, stream=stream)
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"}, json=CODEX_BODY)
    ev = _events(r.text)
    assert ev[-1][0] == "response.failed" and ev[-1][1]["response"]["error"]["code"] == "stream_interrupted"
    assert "response.completed" not in [e[0] for e in ev]


# --- found by the Terminal-Bench pilot (2026-11-12) ----------------------------------------------------------------
def test_claude_code_system_role_messages_join_the_system_prompt():
    # Claude Code 2.1+ sends its environment block as {"role": "system"} inside `messages`;
    # it used to be refused with 400 "Each message needs role 'user' or 'assistant'".
    body = {**CLAUDE_BODY, "thinking": {"type": "adaptive"}, "output_config": {"effort": "xhigh"},
            "context_management": {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]},
            "messages": [{"role": "user", "content": [{"type": "text", "text": "fix the repo"}]},
                         {"role": "system", "content": [{"type": "text", "text": "# Environment\ncwd: /app",
                                                         "cache_control": {"type": "ephemeral"}}]}]}
    chat = protocols.anthropic_to_chat(body)
    assert [m["role"] for m in chat["messages"]] == ["system", "user"]
    assert chat["messages"][0]["content"] == "You are Claude Code.\n\n# Environment\ncwd: /app"
    assert chat["reasoning_effort"] == "high"
    # adaptive thinking without a usable effort leaves the model default
    assert "reasoning_effort" not in protocols.anthropic_to_chat({**body, "output_config": {}})


def test_messages_endpoint_accepts_system_role_messages(env):
    seen, key = _upstream(env, reply=TOOL_REPLY)
    body = {**CLAUDE_BODY, "messages": [*CLAUDE_BODY["messages"], {"role": "system", "content": "be brief"}]}
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json=body)
    assert r.status_code == 200, r.text
    assert [m["role"] for m in seen[0]["messages"]].count("system") == 1
    assert seen[0]["messages"][0]["content"].endswith("You are Claude Code.\n\nbe brief")


def test_responses_websocket_handshake_gets_426(env):
    # Codex tries WebSocket first and switches to HTTP only on 426 Upgrade Required;
    # a 404 made it retry the handshake 5 times per session.
    r = env.client.get("/v1/responses")
    assert r.status_code == 426 and r.json()["error"]["code"] == "websocket_not_supported"
    from starlette.testclient import WebSocketDenialResponse
    try:
        with env.client.websocket_connect("/v1/responses"):
            raise AssertionError("handshake must be refused")
    except WebSocketDenialResponse as denied:
        assert denied.status_code == 426


def test_context_overflow_uses_anthropic_wording_for_claude_code(env):
    # Claude Code compacts and retries only on "prompt is too long: N tokens > M maximum".
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    body = {**CLAUDE_BODY, "model": "model-1.0",
            "messages": [{"role": "user", "content": "salom dunyo " * 7000}]}
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json=body)
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
    import re
    assert re.fullmatch(r"prompt is too long: \d+ tokens > 16384 maximum", r.json()["error"]["message"]), r.text
    # Codex reads the code instead, which stays as it was
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"},
                        json={"model": "model-1.0", "input": "salom dunyo " * 7000})
    assert r.status_code == 400 and r.json()["error"]["code"] == "context_length_exceeded"


def test_responses_without_max_output_tokens_get_the_model_limit(env):
    # Codex never sends max_output_tokens; the generic 4096 default was spent on reasoning alone.
    seen, key = _upstream(env, reply=TOOL_REPLY)
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"},
                        json={"model": "agent-model", "input": "hello"})
    assert r.status_code == 200, r.text
    assert seen[0]["max_tokens"] == env.db.setting_int("max_max_tokens")
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"},
                        json={"model": "agent-model", "input": "hello", "max_output_tokens": 300})
    assert seen[1]["max_tokens"] == 300
    # plain chat completions keep the configured default
    r = env.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                        json={"model": "agent-model", "messages": [{"role": "user", "content": "hello"}]})
    assert seen[2]["max_tokens"] == env.db.setting_int("default_max_tokens")


def test_responses_cut_at_the_token_limit_is_incomplete_not_completed(env):
    stream = ['data: {"choices":[{"index":0,"delta":{"reasoning":"thinking..."}}]}\n\n',
              'data: {"choices":[{"index":0,"delta":{},"finish_reason":"length"}]}\n\n',
              'data: {"choices":[],"usage":{"prompt_tokens":6277,"completion_tokens":4096}}\n\n', "data: [DONE]\n\n"]
    _, key = _upstream(env, stream=stream)
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"}, json=CODEX_BODY)
    ev = _events(r.text)
    assert ev[-1][0] == "response.incomplete" and "response.completed" not in [e[0] for e in ev]
    assert ev[-1][1]["response"]["incomplete_details"] == {"reason": "max_output_tokens"}
    assert ev[-1][1]["response"]["usage"]["output_tokens"] == 4096


def test_messages_tool_call_cut_at_max_tokens_reports_max_tokens(env):
    stream = _sse_chunks({"tool_calls": [{"index": 0, "id": "call_9", "type": "function",
                                          "function": {"name": "Read", "arguments": '{"file_pa'}}]}, finish="length")
    _, key = _upstream(env, stream=stream)
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json={**CLAUDE_BODY, "stream": True})
    events = _events(r.text)
    final = [e for e in events if e[0] == "message_delta"][-1][1]
    assert final["delta"]["stop_reason"] == "max_tokens"
    assert not any(e[0] == "content_block_start" and e[1]["content_block"]["type"] == "tool_use" for e in events)


def test_messages_interleaved_parallel_tools_keep_their_ids_and_arguments(env):
    stream = _sse_chunks(
        {"tool_calls": [
            {"index": 0, "id": "call_first", "function": {"name": "Read", "arguments": '{"file":"'}},
            {"index": 1, "id": "call_second", "function": {"name": "Read", "arguments": '{"file":"'}},
        ]},
        {"tool_calls": [{"index": 1, "function": {"arguments": 'second.txt"}'}}]},
        {"tool_calls": [{"index": 0, "function": {"arguments": 'first.txt"}'}}]},
        finish="tool_calls",
    )
    seen, key = _upstream(env, stream=stream)
    headers = {"x-api-key": key}
    body = {**CLAUDE_BODY, "stream": True, "messages": [{"role": "user", "content": "Read both files."}]}
    response = env.client.post("/v1/messages", headers=headers, json=body)
    events = _events(response.text)
    blocks = {d["index"]: d["content_block"] for kind, d in events if kind == "content_block_start"}
    for kind, delta in events:
        if kind == "content_block_delta" and delta["delta"]["type"] == "input_json_delta":
            blocks[delta["index"]]["input"] = json.loads(delta["delta"]["partial_json"])
    calls = list(blocks.values())
    assert [(b["id"], b["name"], b["input"]) for b in calls] == [
        ("call_first", "Read", {"file": "first.txt"}),
        ("call_second", "Read", {"file": "second.txt"}),
    ]
    assert dict(events)["message_delta"]["delta"]["stop_reason"] == "tool_use"
    results = [{"type": "tool_result", "tool_use_id": b["id"], "content": b["input"]["file"]} for b in calls]
    continuation = [*body["messages"], {"role": "assistant", "content": calls}, {"role": "user", "content": results}]
    assert env.client.post("/v1/messages", headers=headers, json={**body, "messages": continuation}).status_code == 200
    messages = seen[-1]["messages"]
    assert [tc["id"] for tc in messages[-3]["tool_calls"]] == ["call_first", "call_second"]
    assert [(m["tool_call_id"], m["content"]) for m in messages[-2:]] == [
        ("call_first", "first.txt"), ("call_second", "second.txt"),
    ]


@pytest.mark.parametrize("streaming", [False, True])
def test_responses_does_not_complete_a_truncated_tool_call(env, streaming):
    call = {"id": "call_cut", "type": "function", "function": {"name": "Read", "arguments": '{"file":"'}}
    reply = {"choices": [{"message": {"role": "assistant", "tool_calls": [call]}, "finish_reason": "length"}]}
    stream = _sse_chunks({"tool_calls": [{**call, "index": 0}]}, finish="length")
    _, key = _upstream(env, reply=reply, stream=stream)
    response = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"},
                               json={**CODEX_BODY, "stream": streaming})
    assert response.status_code == 200
    if streaming:
        events = _events(response.text)
        assert not any(kind in ("response.output_item.done", "response.function_call_arguments.done") for kind, _ in events)
        result = dict(events)["response.incomplete"]["response"]
    else:
        result = response.json()
    assert result["status"] == result["output"][0]["status"] == "incomplete"
    assert result["output"][0]["call_id"] == "call_cut"


def _cache_report(read, written):
    return {"prompt_tokens": 120, "completion_tokens": 30,
            "prompt_tokens_details": {"cached_tokens": read, "cache_write_tokens": written}}


def _enable_cache_hints(env, mode):
    env.app.state.config = replace(env.app.state.config, **{
        f"prompt_cache_{mode}_routes": frozenset({"pool:up-model"})
    })


def test_responses_prefix_cache_keys_are_stable_and_scoped(env):
    seen, key = _upstream(env, reply={**TOOL_REPLY, "usage": _cache_report(80, 5)})
    _enable_cache_hints(env, "openai")
    other_key, _ = add_key(env, env.db.scalar("SELECT id FROM users"))
    body = {**CODEX_BODY, "stream": False, "prompt_cache_key": "stable-project", "prompt_cache_retention": "in_memory"}
    results = [
        env.client.post("/v1/responses", headers={"Authorization": f"Bearer {k}", "User-Agent": "codex-fixture"}, json=body)
        for k in (key, key, other_key)
    ]
    assert all(r.status_code == 200 for r in results)
    assert results[0].json()["usage"]["input_tokens_details"] == {"cached_tokens": 80, "cache_write_tokens": 5}
    assert seen[0]["prompt_cache_key"] == seen[1]["prompt_cache_key"]
    assert seen[0]["prompt_cache_key"] != seen[2]["prompt_cache_key"]
    assert "stable-project" not in seen[0]["prompt_cache_key"] and seen[0]["prompt_cache_retention"] == "in_memory"
    rows = env.db.all("SELECT prompt_tokens, attribution FROM usage_logs")
    assert all(r["prompt_tokens"] == 120 and json.loads(r["attribution"])["prompt_cache_read_tokens"] == 80 for r in rows)
    assert all("stable-project" not in r["attribution"] for r in rows)


def test_openai_hints_do_not_reach_unconfigured_routes(env):
    seen, key = _upstream(env, reply=TOOL_REPLY)
    body = {**CODEX_BODY, "stream": False, "prompt_cache_key": "private-project", "prompt_cache_retention": "24h"}
    result = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"}, json=body)
    assert result.status_code == 200
    assert not any(field.startswith("prompt_cache_") for field in seen[0])


def test_long_opencode_tool_continuation_reuses_a_scoped_cache_key(env):
    seen, key = _upstream(env, reply=TOOL_REPLY)
    _enable_cache_hints(env, "openai")
    other_key, _ = add_key(env, env.db.scalar("SELECT id FROM users"))
    tools = [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object"}}}]
    messages = [{"role": "system", "content": "Stable repository instructions. " * 250},
                {"role": "user", "content": "Read the fixture."}]
    continuation = [*messages, {"role": "assistant", "tool_calls": [
        {"id": "call_read", "type": "function", "function": {"name": "Read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_read", "content": "fixture result"}]
    for auth, history in ((key, messages), (key, continuation), (other_key, continuation)):
        response = env.client.post("/v1/chat/completions", headers={**bearer(auth), "User-Agent": "opencode-fixture"},
                                   json={"model": "agent-model", "messages": history, "tools": tools})
        assert response.status_code == 200
    assert seen[0]["prompt_cache_key"] == seen[1]["prompt_cache_key"] != seen[2]["prompt_cache_key"]
    assert seen[1]["messages"][-1] == continuation[-1]
    assert len(seen[1]["prompt_cache_key"]) == 64
    assert all("prompt_cache_retention" not in sent for sent in seen)


def test_long_messages_marks_only_the_reusable_prefix_on_an_enabled_route(env):
    seen, key = _upstream(env, reply=TOOL_REPLY)
    system = "Stable repository instructions. " * 250
    body = {**CLAUDE_BODY, "system": system}
    assert env.client.post("/v1/messages", headers={"x-api-key": key}, json=body).status_code == 200
    assert "cache_control" not in json.dumps(seen[0])
    _enable_cache_hints(env, "anthropic")
    assert env.client.post("/v1/messages", headers={"x-api-key": key}, json=body).status_code == 200
    message = seen[1]["messages"][0]
    assert message["role"] == "system"
    assert message["content"][-1] == {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
    assert "cache_control" not in json.dumps(seen[1]["messages"][1:])


@pytest.mark.parametrize("wire", ["messages", "responses"])
def test_stream_reports_provider_cache_and_first_output(env, wire):
    stream = _sse_chunks({"role": "assistant"}, {"content": " "}, {"content": "Done."})
    stream[-2] = "data: " + json.dumps({"choices": [], "usage": _cache_report(80, 5)}) + "\n\n"
    _, key = _upstream(env, stream=stream)
    body = CLAUDE_BODY if wire == "messages" else CODEX_BODY
    response = env.client.post(f"/v1/{wire}", headers={"Authorization": f"Bearer {key}"}, json={**body, "stream": True})
    assert response.status_code == 200
    events = dict(_events(response.text))
    if wire == "messages":
        usage = events["message_delta"]["usage"]
        assert usage == {"input_tokens": 35, "output_tokens": 30, "cache_read_input_tokens": 80,
                         "cache_creation_input_tokens": 5}
    else:
        usage = events["response.completed"]["response"]["usage"]
        assert usage["input_tokens_details"] == {"cached_tokens": 80, "cache_write_tokens": 5}
    row = env.db.one("SELECT prompt_tokens, attribution, ttfb_ms FROM usage_logs")
    meta = json.loads(row["attribution"])
    assert row["prompt_tokens"] == 120 and meta["prompt_cache_write_tokens"] == 5
    assert meta["first_output_ms"] >= row["ttfb_ms"]


def test_anthropic_breakpoints_follow_only_enabled_route(env):
    seen, key = _upstream(env, reply=TOOL_REPLY)
    root = {"type": "ephemeral"}
    hint = {"type": "ephemeral", "ttl": "5m"}
    body = {**CLAUDE_BODY, "cache_control": root, "tools": [{**CLAUDE_BODY["tools"][0], "cache_control": hint}],
            "messages": [*CLAUDE_BODY["messages"][:-1],
                         {"role": "user", "content": [{**CLAUDE_BODY["messages"][-1]["content"][0], "cache_control": hint},
                                                       {"type": "text", "text": "Continue", "cache_control": root}]}]}
    assert env.client.post("/v1/messages", headers={"x-api-key": key}, json=body).status_code == 200
    assert "cache_control" not in json.dumps(seen[0])
    _enable_cache_hints(env, "anthropic")
    assert env.client.post("/v1/messages", headers={"x-api-key": key}, json=body).status_code == 200
    marked = seen[1]
    assert marked["cache_control"] == root
    assert marked["messages"][0]["content"][-1]["cache_control"] == root
    assert marked["tools"][0]["cache_control"] == hint
    tool = next(m for m in marked["messages"] if m["role"] == "tool")
    assert tool["tool_call_id"] == "toolu_1" and tool["content"][0]["cache_control"] == hint
    assert marked["messages"][-1]["content"][0]["cache_control"] == root


def test_opaque_compaction_needs_client_summary():
    with pytest.raises(protocols.BadRequest, match="compact locally"):
        protocols.responses_to_chat({**CODEX_BODY, "input": [{"type": "compaction", "encrypted_content": "opaque"}]})
    # A server-side compaction request is ignored, not refused: the session keeps running.
    chat = protocols.anthropic_to_chat({**CLAUDE_BODY, "context_management": {"edits": [{"type": "compact_20260112"}]}})
    assert chat["messages"] and "context_management" not in chat
    summary = {"role": "user", "content": "Summary: unit tests passed; keep the last failing case."}
    translated, _ = protocols.responses_to_chat({**CODEX_BODY, "input": [summary]})
    assert translated["messages"][-1] == summary


def test_chat_client_records_automatic_prefix_metrics_without_cache_hints(env):
    data = {**TOOL_REPLY, "usage": {"prompt_tokens": 50, "completion_tokens": 9, "prompt_cache_hit_tokens": 32}}
    seen, key = _upstream(env, reply=data)
    response = env.client.post("/v1/chat/completions", headers={
        "Authorization": f"Bearer {key}", "User-Agent": "opencode-fixture",
    }, json={"model": "agent-model", "messages": [{"role": "user", "content": "Continue the session."}]})
    assert response.status_code == 200 and response.json()["usage"]["prompt_tokens_details"]["cached_tokens"] == 32
    meta = json.loads(env.db.scalar("SELECT attribution FROM usage_logs"))
    assert meta["prompt_cache_read_tokens"] == 32 and meta["client"] == "opencode"
    assert "prompt_cache_key" not in seen[0]


def test_legacy_answer_replay_is_not_counted_as_a_prompt_cache_hit():
    data = {"cached": True, "usage": _cache_report(120, 0)}
    assert protocols.chat_to_responses(data, "fixture", set())["usage"]["input_tokens_details"] == {"cached_tokens": 0}


def _slow_upstream(env, stream, pause, monkeypatch):
    # The test transport hands the whole body at once, so the silence goes between the first
    # chunk and the rest, where the gateway reads the stream.
    _, key = _upstream(env, stream=stream)
    original = protocols.read_chat_sse

    async def slow(chunks):
        first = True
        async for item in original(chunks):
            yield item
            if first:
                first = False
                await asyncio.sleep(pause)        # the provider thinks and sends nothing at all
    monkeypatch.setattr(protocols, "read_chat_sse", slow)
    return key


def test_a_silent_think_shows_as_live_thinking_in_claude_clients(env, monkeypatch):
    # 2026-12-04: the provider does not stream thinking; Claude Desktop sat on a blank screen for
    # 165 s. While nothing arrives, the keep-alive opens an empty thinking block (no text: a line
    # of its own showed twice, as "Thinking Thinking…").
    from app import gateway
    monkeypatch.setattr(gateway, "PING_EVERY", 0.05)
    key = _slow_upstream(env, _sse_chunks({"content": "Done."}), 0.3, monkeypatch)
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json={
        **CLAUDE_BODY, "stream": True, "thinking": {"type": "adaptive"}})
    ev = _events(r.text)
    starts = [e[1]["content_block"]["type"] for e in ev if e[0] == "content_block_start"]
    assert starts == ["thinking", "text"]
    marks = [e for e in ev if e[0] == "content_block_delta" and e[1]["delta"]["type"] == "thinking_delta"]
    assert marks == []
    assert sum(1 for e in ev if e[0] == "ping") >= 2          # the connection is still kept alive
    sig = [e for e in ev if e[0] == "content_block_delta" and e[1]["delta"]["type"] == "signature_delta"]
    assert len(sig) == 1 and sig[0][1]["index"] == 0
    text = "".join(e[1]["delta"]["text"] for e in ev if e[0] == "content_block_delta" and e[1]["delta"]["type"] == "text_delta")
    assert text == "Done." and [e[0] for e in ev][-1] == "message_stop"


def test_without_thinking_on_the_keep_alive_is_only_a_ping(env, monkeypatch):
    from app import gateway
    monkeypatch.setattr(gateway, "PING_EVERY", 0.05)
    key = _slow_upstream(env, _sse_chunks({"content": "Done."}), 0.3, monkeypatch)
    body = {k: v for k, v in CLAUDE_BODY.items() if k != "thinking"}
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json={**body, "stream": True})
    ev = _events(r.text)
    assert [e[1]["content_block"]["type"] for e in ev if e[0] == "content_block_start"] == ["text"]
    assert any(e[0] == "ping" for e in ev)


def test_messages_keeps_alive_while_tool_arguments_arrive_continuously(env, monkeypatch):
    from app import gateway

    monkeypatch.setattr(gateway, "PING_EVERY", 0.05)
    chunks = [{"tool_calls": [{"index": 0, "id": "call_read",
                               "function": {"name": "Read", "arguments": '{"file_path":"'}}]}]
    chunks.extend({"tool_calls": [{"index": 0, "function": {"arguments": "x"}}]} for _ in range(20))
    chunks.append({"tool_calls": [{"index": 0, "function": {"arguments": '"}'}}]})
    _, key = _upstream(env, stream=_sse_chunks(*chunks, finish="tool_calls"))
    original = protocols.read_chat_sse

    async def paced_stream(source):
        async for item in original(source):
            yield item
            await asyncio.sleep(0.01)

    monkeypatch.setattr(protocols, "read_chat_sse", paced_stream)
    response = env.client.post("/v1/messages", headers={"x-api-key": key}, json={**CLAUDE_BODY, "stream": True})
    events = _events(response.text)
    tool_start = next(i for i, (kind, obj) in enumerate(events)
                      if kind == "content_block_start" and obj["content_block"]["type"] == "tool_use")
    assert any(kind == "ping" for kind, _ in events[:tool_start])
    assert dict(events)["message_delta"]["delta"]["stop_reason"] == "tool_use"


def test_slow_translated_stream_bounds_read_ahead_and_closes_upstream(monkeypatch):
    from app import gateway
    from app.config import Config

    limit = 2
    monkeypatch.setattr(gateway, "TRANSLATED_STREAM_BUFFER", limit)

    async def exercise():
        produced = 0
        full = asyncio.Event()
        closed = asyncio.Event()
        app = FastAPI()
        app.state.config = Config()

        async def source():
            nonlocal produced
            try:
                for chunk in _sse_chunks(*({"content": "fixture"} for _ in range(40))):
                    produced += 1
                    if produced == limit + 2:  # one consumed, two queued, one waiting for room
                        full.set()
                    yield chunk.encode()
            finally:
                closed.set()

        async def proxy(request, endpoint):
            return StreamingResponse(source())

        async def receive():
            return {"type": "http.request", "body": json.dumps({**CLAUDE_BODY, "stream": True}).encode()}

        monkeypatch.setattr(gateway, "proxy", proxy)
        response = await gateway.anthropic_messages(Request({"type": "http", "app": app}, receive))
        events = response.body_iterator
        try:
            first = await asyncio.wait_for(anext(events), timeout=1)
            assert b"message_start" in first
            await asyncio.wait_for(full.wait(), timeout=1)
            await asyncio.sleep(0)
            assert produced == limit + 2
        finally:
            await asyncio.wait_for(events.aclose(), timeout=1)
        assert closed.is_set()

    asyncio.run(exercise())
