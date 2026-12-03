import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

path = Path(__file__).parents[2] / "bench" / "agent-cache" / "run.py"
spec = importlib.util.spec_from_file_location("gateway_agent_cache_bench", path)
bench = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bench
spec.loader.exec_module(bench)


@pytest.mark.parametrize("client_name", bench.WIRES)
def test_benchmark_keeps_16_turns_and_checks_the_tool_result(client_name):
    wire = bench.WIRES[client_name]
    invocations = []

    def fixture(req):
        body = json.loads(req.content)
        invocations.append(req.headers["X-SF-Session"])
        history = body.get("input") or body["messages"]
        last = history[-1]
        tool_reply = len(invocations) == 16
        if tool_reply:
            assert body["tools"]
            deltas = {
                "chat/completions": [{"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "call_fixture", "function": {
                        "name": "read_fixture", "arguments": '{"index":16}'}}]}}]}],
                "messages": [{"type": "content_block_start", "index": 0,
                              "content_block": {"type": "tool_use", "id": "call_fixture", "name": "read_fixture"}},
                             {"type": "content_block_delta", "index": 0, "delta": {"partial_json": '{"index":16}'}}],
                "responses": [{"type": "response.output_item.added", "output_index": 0,
                               "item": {"type": "function_call", "call_id": "call_fixture", "name": "read_fixture"}},
                              {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": '{"index":16}'}],
            }[wire]
        else:
            result_turn = len(invocations) == 17
            text = "FIXTURE-16" if result_turn else f"CASE-{len(invocations):02}"
            assert text in json.dumps(last)
            deltas = {
                "chat/completions": [{"choices": [{"delta": {"content": text}}]}],
                "messages": [{"type": "content_block_delta", "index": 0, "delta": {"text": text}}],
                "responses": [{"type": "response.output_text.delta", "delta": text}],
            }[wire]
        usage = {"input_tokens": 1100, "input_tokens_details": {"cached_tokens": 400}}
        final = {"chat/completions": [{"usage": usage}, "[DONE]"],
                 "messages": [{"type": "message_delta", "usage": {
                     "input_tokens": 670, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 30}},
                    {"type": "message_stop"}],
                 "responses": [{"type": "response.completed", "response": {"usage": usage}}]}[wire]
        events = "".join("data: " + (line if isinstance(line, str) else json.dumps(line)) + "\n\n" for line in deltas + final)
        return httpx.Response(200, text=events)

    url = str(httpx.URL(scheme="http", host="fixture"))
    with httpx.Client(transport=httpx.MockTransport(fixture)) as client:
        rows = bench.conversation(client, url, client_name, "sample")
    assert len(rows) == 17 and all(r["correct"] for r in rows)
    assert len(set(invocations)) == 1
    assert all(r["cache_read_tokens"] == 400 and r["input_tokens"] == 1100 for r in rows)
