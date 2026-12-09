"""Tool calling for Claude Code and Codex desktop across providers (2026-12-09 compatibility run).

- Codex in code mode (gpt-6.x) sends its tools as an "additional_tools" input item, grouped in
  namespaces; they never reached the model, which answered "I can't write files".
- Namespaced tools (MCP servers, multi_agent) were dropped for every model.
- The apply_patch grammar was dropped; DeepSeek and Gemini wrote unified diffs instead.
- Google's OpenAI-compatible API sends parallel calls without "index" and ends with "stop":
  two calls merged into '{"city":"Paris"}{"city":"Tokyo"}'.
- Gemini 3 refuses a replayed tool call that has no thought signature.
- A stream with no usage from upstream gave clients no usage at all.
"""
import json

from app import gateway, protocols
from .conftest import add_model
from .test_protocols import _events, _upstream

GRAMMAR = 'start: begin_patch hunk+ end_patch\nbegin_patch: "*** Begin Patch" LF'

CODE_MODE_BODY = {
    "model": "agent-model", "stream": True, "instructions": "You are Codex.",
    "input": [
        {"type": "additional_tools", "tools": [
            {"type": "namespace", "name": "functions", "tools": [
                {"type": "custom", "name": "exec", "description": "Run JavaScript.",
                 "format": {"type": "grammar", "syntax": "lark", "definition": GRAMMAR}},
                {"type": "function", "name": "wait", "description": "Wait.", "parameters": {"type": "object", "properties": {}}}]},
            {"type": "namespace", "name": "collaboration", "tools": [
                {"type": "function", "name": "spawn_agent", "description": "Spawn.", "parameters": {"type": "object", "properties": {}}}]}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "write hello.txt"}]},
    ],
}

CLASSIC_BODY = {
    "model": "agent-model", "stream": True,
    "tools": [
        {"type": "function", "name": "exec_command", "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}}},
        {"type": "namespace", "name": "mcp__node_repl", "tools": [
            {"type": "function", "name": "js", "description": "Run JS.", "parameters": {"type": "object", "properties": {"code": {"type": "string"}}}}]},
        {"type": "web_search"},
    ],
    "input": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "run js"}]},
        {"type": "function_call", "call_id": "call_0", "name": "js", "namespace": "mcp__node_repl", "arguments": '{"code":"1"}'},
        {"type": "function_call_output", "call_id": "call_0", "output": "1"},
    ],
}


def _names(chat):
    return {t["function"]["name"]: t["function"] for t in chat.get("tools") or []}


def test_code_mode_tools_in_additional_tools_reach_the_model():
    chat, custom = protocols.responses_to_chat(CODE_MODE_BODY)
    tools = _names(chat)
    assert set(tools) == {"exec", "wait", "collaboration__spawn_agent"}
    assert "exec" in custom and tools["exec"]["parameters"]["required"] == ["input"]
    assert "*** Begin Patch" in tools["exec"]["description"] and "lark grammar" in tools["exec"]["description"]
    assert all(m.get("type") != "additional_tools" for m in chat["messages"])


def test_namespaced_tools_are_kept_and_history_calls_use_the_same_name():
    chat, custom = protocols.responses_to_chat(CLASSIC_BODY)
    assert set(_names(chat)) == {"exec_command", "mcp__node_repl__js"}      # web_search is a server tool
    call = next(m for m in chat["messages"] if m.get("tool_calls"))["tool_calls"][0]
    assert call["function"]["name"] == "mcp__node_repl__js"
    assert custom.namespaces["mcp__node_repl__js"] == ("mcp__node_repl", "js")


def test_long_namespaced_names_fit_the_chat_limit():
    body = {**CLASSIC_BODY, "tools": [{"type": "namespace", "name": "mcp__codex_apps__" + "x" * 60, "tools": [
        {"type": "function", "name": "_apply_sensitive_message_label", "parameters": {"type": "object"}}]}]}
    chat, custom = protocols.responses_to_chat(body)
    (name,) = _names(chat)
    assert len(name) <= 64 and custom.namespaces[name][1] == "_apply_sensitive_message_label"


def test_a_namespaced_call_goes_back_to_codex_under_its_namespace():
    _, custom = protocols.responses_to_chat(CLASSIC_BODY)
    s = protocols.ResponsesStream("agent-model", custom)
    s.feed({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                                               "function": {"name": "mcp__node_repl__js", "arguments": '{"code":"2"}'}}]}}]})
    s.feed({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
    done = [e for e in _events(b"".join(s.finish()).decode()) if e[0] == "response.output_item.done"]
    item = done[0][1]["item"]
    assert (item["type"], item["name"], item["namespace"], item["arguments"]) == ("function_call", "js", "mcp__node_repl", '{"code":"2"}')


def test_code_mode_exec_comes_back_as_a_custom_call():
    _, custom = protocols.responses_to_chat(CODE_MODE_BODY)
    reply = {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_9", "type": "function", "function": {"name": "exec", "arguments": json.dumps({"input": "fs.writeFileSync('a','hi')"})}}]}}]}
    item = protocols.chat_to_responses(reply, "agent-model", custom)["output"][0]
    assert (item["type"], item["name"], item["input"]) == ("custom_tool_call", "exec", "fs.writeFileSync('a','hi')")
    assert "namespace" not in item


# --- Google's OpenAI-compatible stream: parallel calls without "index" ----------------------------------------------
def _gemini_stream(usage=False):
    out = ['data: {"id":"g1","choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n']
    for n, city in enumerate(("Paris", "Tokyo")):
        call = {"id": f"call_{n}", "type": "function", "function": {"name": "weather", "arguments": json.dumps({"city": city})}}
        out.append("data: " + json.dumps({"id": "g1", "choices": [{"index": 0, "delta": {"tool_calls": [call]}}]}) + "\n\n")
    out.append('data: {"id":"g1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n')
    if usage:
        out.append('data: {"id":"g1","choices":[],"usage":{"prompt_tokens":80,"completion_tokens":20}}\n\n')
    out.append("data: [DONE]\n\n")
    return out


WEATHER = {"type": "function", "function": {"name": "weather", "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}}


def _chat_chunks(text):
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]


def test_chat_clients_get_an_index_per_call_and_tool_calls_finish(env):
    _, key = _upstream(env, stream=_gemini_stream())
    r = env.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={
        "model": "agent-model", "stream": True, "stream_options": {"include_usage": True}, "tools": [WEATHER],
        "messages": [{"role": "user", "content": "weather in Paris and Tokyo"}]})
    assert r.status_code == 200
    chunks = _chat_chunks(r.text)
    calls = [tc for c in chunks for ch in c.get("choices") or [] for tc in (ch.get("delta") or {}).get("tool_calls") or []]
    assert [(tc["index"], tc["id"]) for tc in calls] == [(0, "call_0"), (1, "call_1")]
    assert [ch["finish_reason"] for c in chunks for ch in c.get("choices") or [] if ch.get("finish_reason")] == ["tool_calls"]
    usage = [c["usage"] for c in chunks if c.get("usage")]
    assert usage and usage[-1]["completion_tokens"] > 0 and usage[-1]["prompt_tokens"] > 0


def test_claude_code_gets_two_tool_uses_with_whole_arguments(env):
    _, key = _upstream(env, stream=_gemini_stream(usage=True))
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json={
        "model": "agent-model", "max_tokens": 1000, "stream": True,
        "tools": [{"name": "weather", "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}],
        "messages": [{"role": "user", "content": "weather in Paris and Tokyo"}]})
    events = _events(r.text)
    assert not [e for e in events if e[0] == "error"]
    starts = [e[1]["content_block"] for e in events if e[0] == "content_block_start"]
    assert [(b["type"], b["id"]) for b in starts] == [("tool_use", "call_0"), ("tool_use", "call_1")]
    args = {}
    for kind, data in events:
        if kind == "content_block_delta" and data["delta"]["type"] == "input_json_delta":
            args[data["index"]] = args.get(data["index"], "") + data["delta"]["partial_json"]
    assert sorted(json.loads(a)["city"] for a in args.values()) == ["Paris", "Tokyo"]
    assert [e[1]["delta"]["stop_reason"] for e in events if e[0] == "message_delta"] == ["tool_use"]


def test_codex_gets_two_function_calls_and_usage(env):
    _, key = _upstream(env, stream=_gemini_stream())
    r = env.client.post("/v1/responses", headers={"Authorization": f"Bearer {key}"}, json={
        "model": "agent-model", "stream": True,
        "tools": [{"type": "function", "name": "weather", "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}],
        "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "weather in Paris and Tokyo"}]}]})
    events = _events(r.text)
    done = [d["item"] for k, d in events if k == "response.output_item.done"]
    assert [(i["call_id"], json.loads(i["arguments"])["city"]) for i in done] == [("call_0", "Paris"), ("call_1", "Tokyo")]
    completed = [d["response"] for k, d in events if k == "response.completed"][0]
    assert completed["usage"]["input_tokens"] > 0 and completed["usage"]["output_tokens"] > 0


def test_stream_with_no_usage_and_no_ask_shows_none(env):
    _, key = _upstream(env, stream=_gemini_stream())
    r = env.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={
        "model": "agent-model", "stream": True, "tools": [WEATHER], "messages": [{"role": "user", "content": "hi"}]})
    assert '"usage"' not in r.text


# --- Gemini thought signatures -------------------------------------------------------------------------------------
def test_replayed_tool_calls_carry_a_thought_signature_to_gemini(env):
    seen, key = _upstream(env, stream=_gemini_stream(usage=True))
    add_model(env, "gemini-model", upstream="gemini-3.5-flash", provider="pool")
    r = env.client.post("/v1/messages", headers={"x-api-key": key}, json={
        "model": "gemini-model", "max_tokens": 1000, "stream": True,
        "tools": [{"name": "weather", "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}],
        "messages": [
            {"role": "user", "content": "weather in Paris"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "weather", "input": {"city": "Paris"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "sunny"}]}]})
    assert r.status_code == 200
    calls = [c for m in seen[0]["messages"] if m.get("tool_calls") for c in m["tool_calls"]]
    assert calls and all(c["extra_content"]["google"]["thought_signature"] == gateway.GEMINI_SKIP_SIGNATURE for c in calls)


def test_a_signature_gemini_issued_is_kept_and_other_models_get_none(env):
    own = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"},
           "extra_content": {"google": {"thought_signature": "real-sig"}}}
    plain = {"id": "c2", "type": "function", "function": {"name": "f", "arguments": "{}"}}
    out = gateway.gemini_signed([{"role": "assistant", "content": None, "tool_calls": [own, plain]}, {"role": "user", "content": "x"}])
    assert [c["extra_content"]["google"]["thought_signature"] for c in out[0]["tool_calls"]] == ["real-sig", gateway.GEMINI_SKIP_SIGNATURE]
    assert "extra_content" not in plain and out[1] == {"role": "user", "content": "x"}

    seen, key = _upstream(env, stream=_gemini_stream(usage=True))           # upstream "up-model": not Gemini
    env.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={
        "model": "agent-model", "stream": True, "messages": [
            {"role": "user", "content": "hi"}, {"role": "assistant", "content": None, "tool_calls": [plain]},
            {"role": "tool", "tool_call_id": "c2", "content": "ok"}]})
    assert "extra_content" not in json.dumps(seen[0]["messages"])
