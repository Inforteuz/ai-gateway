"""Claude's web_search server tool runs in the gateway (2026-12-08).

Claude Code's WebSearch and Claude Desktop's web search send {"type": "web_search_20250305"}, a tool
Anthropic's servers run. The gateway used to drop it silently, so the model answered without
searching. Now it offers the model a `web_search` function, runs the searches itself and answers
with Anthropic's server_tool_use / web_search_tool_result blocks.
"""
import json

import httpx
import pytest
from fastapi import FastAPI, Request

from app import protocols
from cluster import web_search

from .conftest import add_key, add_model, add_user, bearer

SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search", "max_uses": 3}


def _reply(content=None, calls=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"call_{i}", "type": "function",
                              "function": {"name": name, "arguments": json.dumps(args)}}
                             for i, (name, args) in enumerate(calls)]
    return {"id": "x", "object": "chat.completion", "model": "m",
            "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10}}


@pytest.fixture
def setup(env, monkeypatch):
    seen = {"bodies": [], "queries": []}
    script = []
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        seen["bodies"].append(await request.json())
        return script.pop(0)

    async def fake_search(options):
        seen["queries"].append(options["query"])
        if options["query"].startswith("fail"):
            raise web_search.SearchError("Web search is temporarily unavailable.")
        return ("[Web search results]\nnews snippet", [{"title": "News", "url": "https://news.example.com/a"},
                                                       {"title": "Other", "url": "https://other.example.org/b"}])

    monkeypatch.setattr(web_search, "search", fake_search)
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_spill_model": "",
                 "fastpath_enabled": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "claude-x", upstream="claude-x", provider="omni")
    key, _ = add_key(env, add_user(env, balance_som=1000))
    return seen, script, key


def _ask(env, key, text="What happened today?", tools=None, stream=False):
    return env.client.post("/v1/messages", headers=bearer(key), json={
        "model": "claude-x", "max_tokens": 500, "stream": stream, "tools": tools or [SEARCH_TOOL],
        "messages": [{"role": "user", "content": text}]})


def test_the_model_searches_and_the_answer_carries_anthropics_blocks(env, setup):
    seen, script, key = setup
    script += [_reply(calls=[("web_search", {"query": "today news"})]), _reply("It rained. [news.example.com]")]
    r = _ask(env, key)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [b["type"] for b in body["content"]] == ["server_tool_use", "web_search_tool_result", "text"]
    assert body["content"][0]["input"] == {"query": "today news"}
    assert body["content"][1]["tool_use_id"] == body["content"][0]["id"]
    assert [x["url"] for x in body["content"][1]["content"]] == ["https://news.example.com/a", "https://other.example.org/b"]
    assert body["stop_reason"] == "end_turn" and body["usage"]["server_tool_use"]["web_search_requests"] == 1
    assert seen["queries"] == ["today news"]
    first, second = seen["bodies"]
    assert [t["function"]["name"] for t in first["tools"]] == ["web_search"]
    assert second["messages"][-1]["role"] == "tool" and "news snippet" in second["messages"][-1]["content"]


def test_claude_codes_websearch_request_searches_at_once(env, setup):
    seen, script, key = setup
    script += [_reply(calls=[("web_search", {"query": "omniroute release"})]), _reply("Found it.")]
    r = _ask(env, key, text="Perform a web search for the query: omniroute release")
    assert r.status_code == 200
    assert seen["bodies"][0]["tool_choice"] == "required"
    assert "tool_choice" not in seen["bodies"][1]


def test_streaming_client_gets_the_same_blocks_as_events(env, setup):
    seen, script, key = setup
    script += [_reply(calls=[("web_search", {"query": "q"})]), _reply("Answer.")]
    r = _ask(env, key, stream=True)
    assert r.status_code == 200
    events = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    kinds = [e["type"] for e in events]
    assert kinds[0] == "message_start" and kinds[-1] == "message_stop"
    starts = [e["content_block"]["type"] for e in events if e["type"] == "content_block_start"]
    assert starts == ["server_tool_use", "web_search_tool_result", "text"]
    text = "".join(e["delta"].get("text", "") for e in events if e["type"] == "content_block_delta")
    assert text == "Answer."
    assert json.loads(next(e["delta"]["partial_json"] for e in events
                           if e["type"] == "content_block_delta" and e["delta"]["type"] == "input_json_delta")) == {"query": "q"}


def test_a_failed_search_is_reported_and_the_model_still_answers(env, setup):
    seen, script, key = setup
    script += [_reply(calls=[("web_search", {"query": "fail please"})]), _reply("I could not search.")]
    body = _ask(env, key).json()
    assert body["content"][1]["content"] == {"type": "web_search_tool_result_error", "error_code": "unavailable"}
    assert body["content"][-1]["text"] == "I could not search."
    assert seen["bodies"][1]["messages"][-1]["content"].startswith("Error:")


def test_searches_stop_at_max_uses(env, setup):
    seen, script, key = setup
    tool = {**SEARCH_TOOL, "max_uses": 1}
    script += [_reply(calls=[("web_search", {"query": "one"})]),
               _reply(calls=[("web_search", {"query": "two"})])]          # asks again past the limit
    body = _ask(env, key, tools=[tool]).json()
    assert seen["queries"] == ["one"]
    assert "tools" not in seen["bodies"][1]                                  # no search offered any more
    assert [b["type"] for b in body["content"]] == ["server_tool_use", "web_search_tool_result"]
    assert body["stop_reason"] == "end_turn"                                  # the stray call is not handed over


def test_client_tools_still_reach_the_client(env, setup):
    seen, script, key = setup
    read = {"name": "read_file", "description": "Read", "input_schema": {"type": "object", "properties": {}}}
    script += [_reply(calls=[("web_search", {"query": "docs"})]), _reply(calls=[("read_file", {})])]
    body = _ask(env, key, tools=[read, SEARCH_TOOL]).json()
    assert body["content"][-1]["type"] == "tool_use" and body["content"][-1]["name"] == "read_file"
    assert body["stop_reason"] == "tool_use"
    assert sorted(t["function"]["name"] for t in seen["bodies"][0]["tools"]) == ["read_file", "web_search"]
    assert "tool_choice" not in seen["bodies"][0]                             # only a bare search request is forced


def test_allowed_domains_filter_the_results(env, setup):
    seen, script, key = setup
    tool = {**SEARCH_TOOL, "allowed_domains": ["example.com"]}
    script += [_reply(calls=[("web_search", {"query": "x"})]), _reply("ok")]
    body = _ask(env, key, tools=[tool]).json()
    assert seen["queries"] == ["x site:example.com"]
    assert [x["url"] for x in body["content"][1]["content"]] == ["https://news.example.com/a"]


def test_without_the_server_tool_nothing_changes(env, setup):
    seen, script, key = setup
    script += [_reply("plain")]
    r = env.client.post("/v1/messages", headers=bearer(key), json={
        "model": "claude-x", "max_tokens": 50, "messages": [{"role": "user", "content": "hi"}]})
    assert r.json()["content"] == [{"type": "text", "text": "plain"}] and seen["queries"] == []
    assert "tools" not in seen["bodies"][0]


def test_a_client_function_named_web_search_is_left_alone():
    own = {"name": "web_search", "input_schema": {"type": "object"}}
    assert protocols.anthropic_server_search({"tools": [own, SEARCH_TOOL]}) is None
    assert protocols.anthropic_server_search({"tools": [SEARCH_TOOL]})["max_uses"] == 3


def test_earlier_search_turns_reach_the_model_as_text():
    chat = protocols.anthropic_to_chat({"model": "m", "messages": [
        {"role": "user", "content": "news?"},
        {"role": "assistant", "content": [
            {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "news"}},
            {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1",
             "content": [{"type": "web_search_result", "title": "A", "url": "https://a.example"}]},
            {"type": "text", "text": "It rained."}]},
        {"role": "user", "content": "more?"}]})
    text = json.dumps(chat["messages"][1])
    assert "Searched the web for: news" in text and "https://a.example" in text and "It rained." in text
