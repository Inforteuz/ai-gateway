"""Measure one repeatable coding conversation over each agent's API transport."""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field

import httpx

WIRES = {"opencode": "chat/completions", "claude": "messages", "codex": "responses"}
TOOL = {"name": "read_fixture", "description": "Read a numbered test fixture",
        "parameters": {"type": "object", "properties": {"index": {"type": "integer"}}, "required": ["index"]}}


def payload(wire, model, prefix, session, history, tools=False):
    common = {"model": model, "stream": True}
    if wire == "chat/completions":
        mapped = []
        for item in history:
            if item["role"] in ("user", "assistant"):
                mapped.append(item)
            elif item["type"] == "call":
                mapped.append({"role": "assistant", "tool_calls": [{"id": item["id"], "type": "function",
                              "function": {"name": TOOL["name"], "arguments": item["arguments"]}}]})
            else:
                mapped.append({"role": "tool", "tool_call_id": item["id"], "content": item["content"]})
        return {**common, "max_tokens": 96, "stream_options": {"include_usage": True}, "prompt_cache_key": session,
                "messages": [{"role": "system", "content": prefix}, *mapped],
                **({"tools": [{"type": "function", "function": TOOL}]} if tools else {})}
    if wire == "messages":
        mapped = []
        for item in history:
            if item["role"] in ("user", "assistant"):
                mapped.append(item)
            elif item["type"] == "call":
                mapped.append({"role": "assistant", "content": [{"type": "tool_use", "id": item["id"],
                               "name": TOOL["name"], "input": json.loads(item["arguments"])}]})
            else:
                mapped.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": item["id"],
                               "content": item["content"]}]})
        return {**common, "max_tokens": 96, "system": [{"type": "text", "text": prefix,
                "cache_control": {"type": "ephemeral"}}], "messages": mapped,
                **({"tools": [{"name": TOOL["name"], "description": TOOL["description"],
                               "input_schema": TOOL["parameters"]}]} if tools else {})}
    mapped = []
    for item in history:
        if item["role"] in ("user", "assistant"):
            mapped.append(item)
        elif item["type"] == "call":
            mapped.append({"type": "function_call", "call_id": item["id"], "name": TOOL["name"],
                           "arguments": item["arguments"]})
        else:
            mapped.append({"type": "function_call_output", "call_id": item["id"], "output": item["content"]})
    return {**common, "max_output_tokens": 96, "instructions": prefix, "input": mapped, "prompt_cache_key": session,
            **({"tools": [{"type": "function", **TOOL}]} if tools else {})}


@dataclass
class Reply:
    text: str = ""
    calls: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    complete: bool = False
    error: bool = False
    first_ms: float | None = None

    def record_call(self, index, call_id="", name="", args=""):
        call = self.calls.setdefault(index, ["", "", ""])
        if call_id:
            call[0] = call_id
        call[1] += name
        call[2] += args

    def feed(self, obj):
        kind = obj.get("type")
        text = ""
        if obj.get("error") or kind in {"error", "response.failed", "response.incomplete"}:
            self.error = True
        if "usage" in obj:
            self.usage.update(obj["usage"])
        if kind == "message_start":
            self.usage.update(obj["message"].get("usage") or {})
        if kind == "content_block_start":
            block = obj["content_block"]
            if block["type"] == "tool_use":
                self.record_call(obj["index"], block["id"], block["name"])
        if kind == "content_block_delta":
            delta = obj["delta"]
            text = delta.get("text", "")
            if delta.get("partial_json"):
                self.record_call(obj["index"], args=delta["partial_json"])
        if kind == "response.output_text.delta":
            text = obj.get("delta", "")
        if kind == "response.output_item.added" and obj["item"]["type"] == "function_call":
            self.record_call(obj["output_index"], obj["item"]["call_id"], obj["item"]["name"])
        if kind == "response.function_call_arguments.delta":
            self.record_call(obj["output_index"], args=obj.get("delta", ""))
        if kind == "response.completed":
            self.usage.update(obj["response"].get("usage") or {})
        if kind in {"message_stop", "response.completed"}:
            self.complete = True
        for choice in obj.get("choices") or []:
            delta = choice.get("delta") or {}
            text += delta.get("content") or ""
            for call in delta.get("tool_calls") or []:
                fn = call.get("function") or {}
                self.record_call(call.get("index", 0), call.get("id", ""), fn.get("name", ""), fn.get("arguments", ""))
            if choice.get("finish_reason") == "length":
                self.error = True
        self.text += text


def request(client, base, wire, body, session, client_name, receipts=False):
    start = time.perf_counter()
    reply = Reply()
    headers = {"User-Agent": f"{client_name}-cache-bench", "X-SF-Session": session}
    if receipts:
        headers["Idempotency-Key"] = uuid.uuid4().hex
    with client.stream("POST", f"{base.rstrip('/')}/{wire}", json=body, headers=headers) as response:
        if response.status_code >= 400:
            return reply, {"status": response.status_code, "correct": False}
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            data = line[6:]
            if data == "[DONE]":
                reply.complete = True
                break
            reply.feed(json.loads(data))
            if reply.first_ms is None and (reply.text.strip() or reply.calls):
                reply.first_ms = round((time.perf_counter() - start) * 1000, 1)
    elapsed = round((time.perf_counter() - start) * 1000, 1)
    cost = None
    location = response.headers.get("Location", "")
    if receipts and re.fullmatch(r"/v1/requests/req_[a-f0-9]{24}", location):
        origin = httpx.URL(base)
        result = client.get(origin.copy_with(path=location, query=None))
        if result.is_success:
            cost = result.json().get("cost")
    usage = reply.usage
    details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens", usage.get("cache_read_input_tokens", usage.get("prompt_cache_hit_tokens")))
    input_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
    if wire == "messages" and input_tokens is not None:
        input_tokens += (usage.get("cache_read_input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0)
    return reply, {
        "status": 200, "first_output_ms": reply.first_ms,
        "total_ms": elapsed,
        "input_tokens": input_tokens,
        "cache_read_tokens": cached,
        "cost_micro_som": cost,
    }


def conversation(client, base, client_name, model, turns=16, *, receipts=False):
    wire = WIRES[client_name]
    session = uuid.uuid4().hex
    prefix = (f"Review fixture {session}. Reply with just the requested marker. " +
              "\n".join(f"File {i:03} contains a deterministic sample; preserve existing interfaces and read test results."
                        for i in range(160)))
    history, results = [], []
    for i in range(1, turns):
        expected = f"CASE-{i:02}"
        history.append({"role": "user", "content": f"Return only the review marker {expected}."})
        reply, result = request(client, base, wire, payload(wire, model, prefix, session, history), session, client_name, receipts)
        results.append({**result, "turn": i, "correct": reply.complete and not reply.error and reply.text.strip() == expected})
        # Fixed prior turns let each route see the same test context even when its answers differ.
        history.append({"role": "assistant", "content": expected})
    history.append({"role": "user", "content": f"Call read_fixture exactly once with index {turns}. Then return its text verbatim."})
    reply, result = request(client, base, wire, payload(wire, model, prefix, session, history, True), session, client_name, receipts)
    correct = False
    if reply.complete and not reply.error and len(reply.calls) == 1:
        call_id, name, arguments = next(iter(reply.calls.values()))
        try:
            correct = name == TOOL["name"] and bool(call_id) and json.loads(arguments) == {"index": turns}
        except ValueError:
            pass
        if correct:
            marker = f"FIXTURE-{turns}"
            history += [{"role": "tool", "type": "call", "id": call_id, "arguments": arguments},
                        {"role": "tool", "type": "result", "id": call_id, "content": marker}]
            follow, final = request(client, base, wire, payload(wire, model, prefix, session, history, True), session, client_name, receipts)
            final_correct = follow.complete and not follow.error and follow.text.strip() == marker and not follow.calls
            results.append({**final, "turn": turns, "phase": "tool_result", "correct": final_correct})
    return [*results[:turns - 1], {**result, "turn": turns, "phase": "tool_call", "correct": correct},
            *results[turns - 1:]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", action="append", required=True, metavar="LABEL=V1_BASE")
    parser.add_argument("--model", required=True)
    parser.add_argument("--turns", type=int, choices=range(15, 21), default=16)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--receipts", action="store_true", help="read billed cost from the gateway receipt")
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error("--repeats must be between 1 and 20")
    key = os.environ.get("SF_BENCH_API_KEY")
    if not key:
        parser.error("set SF_BENCH_API_KEY")
    reports = []
    with httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=120, follow_redirects=False) as client:
        for route in args.route:
            label, _, base = route.partition("=")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", label) or not base.startswith(("https:", "http:")):
                parser.error("use LABEL=V1_BASE")
            for name in WIRES:
                for repeat in range(1, args.repeats + 1):
                    reports.append({"route": label, "client": name, "repeat": repeat,
                                    "turns": conversation(client, base, name, args.model, args.turns, receipts=args.receipts)})
    print(json.dumps(reports, indent=2))


if __name__ == "__main__":
    main()
