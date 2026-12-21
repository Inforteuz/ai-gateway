"""Anthropic Messages and OpenAI Responses on top of the gateway's chat completions.

Claude apps (Claude Code, Claude Desktop in third-party mode) speak the Anthropic
Messages API; current Codex speaks the OpenAI Responses API. The gateway's whole
pipeline — keys, billing, routing, fallbacks, streaming guards — is built around
/v1/chat/completions, so these two protocols are translated at the edge instead of
being implemented again:

    client body  --to_chat-->  chat completions body  --> proxy() -->
    chat JSON / SSE  --from_chat / *Stream-->  client protocol

Everything here is pure (no I/O), so it is tested on its own. Reasoning text is
not passed back to the clients: Anthropic thinking blocks need a signature the
upstream cannot give, and the cluster's "[gateway] waiting" note is not the
model's. Long silences become `ping` events instead.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from typing import Any, AsyncIterator

from . import prompt_cache


class BadRequest(ValueError):
    """The client's body cannot be translated; becomes a 400 in its protocol."""


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def _text_of(blocks: Any) -> str:
    if isinstance(blocks, str):
        return blocks
    out = []
    for b in blocks or []:
        if isinstance(b, dict) and b.get("type") in ("text", "input_text", "output_text"):
            out.append(str(b.get("text") or ""))
    return "\n".join(out)


def _image_part(block: Any) -> dict | None:
    """An Anthropic `image` or a Responses `input_image` block as a chat completions part."""
    if not isinstance(block, dict):
        return None
    if block.get("type") == "input_image" and isinstance(block.get("image_url"), str):
        return {"type": "image_url", "image_url": {"url": block["image_url"]}}
    src = block.get("source") if block.get("type") == "image" else None
    if not isinstance(src, dict):
        return None
    if src.get("type") == "base64":
        return {"type": "image_url", "image_url": {
            "url": f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"}}
    if src.get("type") == "url":
        return {"type": "image_url", "image_url": {"url": str(src.get("url") or "")}}
    return None


def _tool_content(text: str, blocks: Any):
    """A tool result's text, with its pictures as parts when it has any (app/tool_images.py)."""
    images = [p for b in blocks if (p := _image_part(b))] if isinstance(blocks, list) else []
    return ([{"type": "text", "text": text}] if text else []) + images if images else text


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def _effort_from_budget(budget: Any) -> str:
    try:
        n = int(budget)
    except (TypeError, ValueError):
        return "medium"
    return "low" if n <= 2048 else "medium" if n <= 8192 else "high"


# =============================================================================================
# Anthropic Messages
# =============================================================================================
_STOP_TO_ANTHROPIC = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use",
                      "function_call": "tool_use", "content_filter": "refusal"}


def _with_cache(target: dict, source: dict, enabled: bool) -> dict:
    hint = prompt_cache.cache_control(source.get("cache_control")) if enabled else None
    return {**target, "cache_control": hint} if hint else target


def _parts_content(parts: list[dict], separator: str = "\n"):
    if all(part["type"] == "text" for part in parts):
        if not any("cache_control" in part for part in parts):
            return separator.join(part["text"] for part in parts)
        return [{**part, "text": separator + part["text"]} if i else part for i, part in enumerate(parts)]
    return parts


def _system_content(groups: list, cache_hints: bool):
    system = "\n\n".join(text for group in groups if (text := _text_of(group)))
    if not cache_hints or not any(isinstance(group, list) for group in groups):
        return system
    parts = []
    for group in groups:
        if not _text_of(group):
            continue
        blocks = group if isinstance(group, list) else [{"type": "text", "text": group}]
        separator = "\n\n" if parts else ""
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") not in ("text", "input_text", "output_text"):
                continue
            parts.append(_with_cache({"type": "text", "text": separator + str(block.get("text") or "")}, block, True))
            separator = "\n"
    return parts if any("cache_control" in part for part in parts) else system


_CLIENT_COMPACTION = (
    "Native compaction is unavailable on this gateway. Configure the client to compact locally "
    "and send the resulting text summary with the recent messages."
)


def _native_compaction(edits):
    return isinstance(edits, list) and any(
        isinstance(edit, dict) and str(edit.get("type") or "").startswith("compact") for edit in edits)


def anthropic_to_chat(body: dict, *, cache_hints: bool = False) -> dict:
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise BadRequest("`messages` must be a non-empty list.")
    out: list[dict] = []
    # `context_management` asks the server to compact or clear old turns. The gateway does not do
    # that, and the field is not forwarded: a request carrying it still runs, as it did before.
    # Refusing it would break long Claude Code / Claude Desktop sessions that turn it on.
    # Claude Code 2.1+ also puts {"role": "system"} entries (environment notes, reminders) inside
    # `messages`. They join the top-level system prompt: several upstream chat templates accept a
    # system message only at the start, and the text is still an instruction, not a user turn.
    system_parts = [body["system"]] if body.get("system") else []
    for m in msgs:
        if isinstance(m, dict) and m.get("role") == "system":
            system_parts.append(m.get("content"))
    system_text = _system_content(system_parts, cache_hints)
    if system_text:
        out.append({"role": "system", "content": system_text})
    for m in msgs:
        if isinstance(m, dict) and m.get("role") == "system":
            continue
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            raise BadRequest("Each message needs role 'user', 'assistant' or 'system'.")
        role, content = m["role"], m.get("content")
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if not isinstance(content, list):
            raise BadRequest("Message content must be a string or a list of blocks.")
        if _native_compaction(content):
            raise BadRequest(_CLIENT_COMPACTION)
        if role == "assistant":
            text, calls = [], []
            for b in content:
                t = b.get("type") if isinstance(b, dict) else None
                if t == "text":
                    text.append(_with_cache({"type": "text", "text": str(b.get("text") or "")}, b, cache_hints))
                elif t == "tool_use":
                    calls.append(_with_cache({"id": str(b.get("id") or _id("toolu")), "type": "function",
                                              "function": {"name": str(b.get("name") or ""),
                                                           "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}},
                                             b, cache_hints))
                elif t == "server_tool_use" and b.get("name") == SEARCH_TOOL:
                    query = str((b.get("input") or {}).get("query") or "")
                    text.append({"type": "text", "text": f"[Searched the web for: {query}]"})
                elif t == "web_search_tool_result":
                    rows = [f"- {r.get('title') or ''}: {r.get('url')}" for r in b.get("content") or []
                            if isinstance(r, dict) and r.get("url")]
                    if rows:
                        text.append({"type": "text", "text": "[Search results]\n" + "\n".join(rows[:10])})
                # thinking / redacted_thinking: not forwarded (see module docstring)
            msg: dict = {"role": "assistant", "content": _parts_content(text) if text else None}
            if calls:
                msg["tool_calls"] = calls
            if msg["content"] is not None or calls:
                out.append(msg)
            continue
        parts, tool_msgs = [], []
        for b in content:
            t = b.get("type") if isinstance(b, dict) else None
            if t == "text":
                parts.append(_with_cache({"type": "text", "text": str(b.get("text") or "")}, b, cache_hints))
            elif t == "image":
                if image := _image_part(b):
                    parts.append(_with_cache(image, b, cache_hints))
            elif t == "tool_result":
                result = _text_of(b.get("content")) if not isinstance(b.get("content"), str) else b["content"]
                if b.get("is_error"):
                    result = f"Error: {result}"
                tool = {"role": "tool", "tool_call_id": str(b.get("tool_use_id") or ""), "content": _tool_content(result or "", b.get("content"))}
                if cache_hints and (hint := prompt_cache.cache_control(b.get("cache_control"))):
                    images = [p for p in tool["content"] if p["type"] == "image_url"] if isinstance(tool["content"], list) else []
                    tool["content"] = [{"type": "text", "text": result or "", "cache_control": hint}, *images]
                tool_msgs.append(tool)
        # Tool results answer the previous assistant turn, so they come first
        out.extend(tool_msgs)
        if parts:
            out.append({"role": "user", "content": _parts_content(parts)})
    chat: dict = _with_cache({"model": body.get("model"), "messages": out, "stream": bool(body.get("stream"))},
                             body, cache_hints)
    if body.get("max_tokens") is not None:
        chat["max_tokens"] = body["max_tokens"]
    for k in ("temperature", "top_p"):
        if body.get(k) is not None:
            chat[k] = body[k]
    if body.get("stop_sequences"):
        chat["stop"] = body["stop_sequences"]
    tools = [_with_cache({"type": "function", "function": {
        "name": t["name"], "description": t.get("description") or "",
        "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}}, t, cache_hints)
        for t in body.get("tools") or [] if isinstance(t, dict) and t.get("name") and t.get("type") in (None, "custom")]
    if tools:
        chat["tools"] = tools
        tc = body.get("tool_choice") or {}
        kind = tc.get("type") if isinstance(tc, dict) else None
        if kind == "any":
            chat["tool_choice"] = "required"
        elif kind == "tool" and tc.get("name"):
            chat["tool_choice"] = {"type": "function", "function": {"name": tc["name"]}}
        elif kind == "none":
            chat["tool_choice"] = "none"
    thinking = body.get("thinking")
    effort = (body.get("output_config") or {}).get("effort") if isinstance(body.get("output_config"), dict) else None
    if isinstance(thinking, dict):
        if thinking.get("type") == "enabled":
            chat["reasoning_effort"] = _effort_from_budget(thinking.get("budget_tokens"))
        elif thinking.get("type") == "disabled":
            chat["reasoning_effort"] = "none"
        elif thinking.get("type") == "adaptive":
            # Adaptive thinking (Claude Code 2.1+): the depth comes from output_config.effort
            level = {"xhigh": "high", "max": "high"}.get(str(effort), str(effort))
            if level in ("low", "medium", "high"):
                chat["reasoning_effort"] = level
    if chat["stream"]:
        chat["stream_options"] = {"include_usage": True}
    return chat


def _usage(chat: dict | None) -> tuple[int, int]:
    u = (chat or {}).get("usage") or {}
    return int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)


def _anthropic_usage(chat: dict) -> dict:
    pt, ct = _usage(chat)
    counters = prompt_cache.usage_metrics(chat)
    usage = {"input_tokens": pt, "output_tokens": ct}
    for key, output in (("prompt_cache_read_tokens", "cache_read_input_tokens"),
                        ("prompt_cache_write_tokens", "cache_creation_input_tokens")):
        if key in counters:
            usage[output] = counters[key]
            usage["input_tokens"] -= counters[key]
    return usage


def chat_to_anthropic(chat: dict, model: str) -> dict:
    choice = (chat.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content: list[dict] = []
    if msg.get("content"):
        content.append({"type": "text", "text": msg["content"]})
    stop = _STOP_TO_ANTHROPIC.get(choice.get("finish_reason") or "stop", "end_turn")
    for call in (msg.get("tool_calls") or []) if stop != "max_tokens" else []:
        fn = call.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {"_raw": fn.get("arguments")}
        content.append({"type": "tool_use", "id": call.get("id") or _id("toolu"), "name": fn.get("name") or "", "input": args})
    if any(b["type"] == "tool_use" for b in content) and stop != "max_tokens":
        stop = "tool_use"
    return {"id": "msg_" + str(chat.get("id") or uuid.uuid4().hex)[-24:], "type": "message", "role": "assistant",
            "model": model, "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": _anthropic_usage(chat)}


# --- Anthropic's web_search server tool (2026-12-08, owner's call) ----------------------------------
# Claude Code's WebSearch and Claude Desktop's web search send {"type": "web_search_20250305", ...}:
# a tool Anthropic's own servers run. Upstreams here only call functions, so the gateway offers the
# model a `web_search` function, runs each search itself (the cluster's private SearXNG, then a
# keyless public API; cluster/web_search.py) and answers with the blocks Anthropic's API would have:
# server_tool_use + web_search_tool_result, then the model's answer.
SEARCH_TOOL = "web_search"
SEARCH_MAX_USES = 8
# Claude Code's WebSearch sub-request ("Perform a web search for the query: ..."): search at once.
_SEARCH_REQUEST = re.compile(r"^\s*perform a web search for the query", re.I)


def anthropic_server_search(body: dict) -> dict | None:
    """The web_search server tool's settings, or None (not asked for, or the client has its own
    function of that name)."""
    tools = [t for t in (body.get("tools") or []) if isinstance(t, dict)] if isinstance(body, dict) else []
    if any(t.get("name") == SEARCH_TOOL and t.get("type") in (None, "custom") for t in tools):
        return None
    for t in tools:
        if str(t.get("type") or "").startswith("web_search_"):
            try:
                uses = int(t.get("max_uses") or 5)
            except (TypeError, ValueError):
                uses = 5
            domains = lambda key: [str(d).lower().strip(".") for d in (t.get(key) or []) if isinstance(d, str) and d][:20]  # noqa: E731
            return {"max_uses": max(1, min(uses, SEARCH_MAX_USES)), "allowed": domains("allowed_domains"),
                    "blocked": domains("blocked_domains")}
    return None


def search_function_tool() -> dict:
    return {"type": "function", "function": {
        "name": SEARCH_TOOL,
        "description": "Search the web. Returns the titles, URLs and short snippets of current pages. "
                       "Use it for recent events or facts you are not sure of, then cite the URLs you used.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "The search query"}},
                       "required": ["query"]}}}


def anthropic_search_now(body: dict) -> bool:
    """Claude Code's dedicated WebSearch request: its last user turn asks for exactly one search."""
    msgs = body.get("messages") if isinstance(body, dict) else None
    last = next((m for m in reversed(msgs or []) if isinstance(m, dict) and m.get("role") == "user"), None)
    content = (last or {}).get("content")
    text = content if isinstance(content, str) else _text_of(content) if isinstance(content, list) else ""
    return bool(_SEARCH_REQUEST.search(text or ""))


def search_blocks(tool_id: str, query: str, sources: list[dict], error: str | None = None) -> list[dict]:
    """The two blocks Anthropic's API returns for one search."""
    use = {"type": "server_tool_use", "id": tool_id, "name": SEARCH_TOOL, "input": {"query": query}}
    content: list | dict = ({"type": "web_search_tool_result_error", "error_code": error} if error else
                            [{"type": "web_search_result", "title": s.get("title") or "", "url": s["url"],
                              "encrypted_content": "", "page_age": None} for s in sources])
    return [use, {"type": "web_search_tool_result", "tool_use_id": tool_id, "content": content}]


def anthropic_text_block(index: int, text: str) -> list[bytes]:
    """One whole text block of a streamed Messages answer."""
    return [_sse("content_block_start", {"type": "content_block_start", "index": index,
                                         "content_block": {"type": "text", "text": ""}}),
            _sse("content_block_delta", {"type": "content_block_delta", "index": index,
                                         "delta": {"type": "text_delta", "text": text}}),
            _sse("content_block_stop", {"type": "content_block_stop", "index": index})]


def anthropic_message_events(msg: dict, *, start: bool = True, first: int = 0) -> list[bytes]:
    """A finished Messages answer as the SSE events a streaming client expects. `first`: the index of
    its first block, when blocks were already sent before it (a progress line, app/gateway.py)."""
    events = []
    if start:
        events.append(_sse("message_start", {"type": "message_start", "message": {
            **msg, "content": [], "stop_reason": None, "usage": {"input_tokens": msg["usage"].get("input_tokens", 0),
                                                                 "output_tokens": 0}}}))
    for i, b in enumerate(msg["content"], start=first):
        t = b.get("type")
        if t == "text":
            events.append(_sse("content_block_start", {"type": "content_block_start", "index": i,
                                                       "content_block": {"type": "text", "text": ""}}))
            events.append(_sse("content_block_delta", {"type": "content_block_delta", "index": i,
                                                       "delta": {"type": "text_delta", "text": b.get("text") or ""}}))
        elif t in ("tool_use", "server_tool_use"):
            events.append(_sse("content_block_start", {"type": "content_block_start", "index": i,
                                                       "content_block": {**b, "input": {}}}))
            events.append(_sse("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {
                "type": "input_json_delta", "partial_json": json.dumps(b.get("input") or {}, ensure_ascii=False)}}))
        else:
            events.append(_sse("content_block_start", {"type": "content_block_start", "index": i, "content_block": b}))
        events.append(_sse("content_block_stop", {"type": "content_block_stop", "index": i}))
    usage = {k: v for k, v in msg["usage"].items() if k != "input_tokens"}
    events.append(_sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": msg["stop_reason"],
                                                                            "stop_sequence": None}, "usage": usage}))
    events.append(_sse("message_stop", {"type": "message_stop"}))
    return events


def anthropic_wants_thinking(body: dict) -> bool:
    """The client turned thinking on (enabled or adaptive): it knows how to show thinking blocks."""
    thinking = body.get("thinking") if isinstance(body, dict) else None
    return isinstance(thinking, dict) and thinking.get("type") in ("enabled", "adaptive")


class ToolCallIndex:
    """Which call a streamed tool_calls delta belongs to. OpenAI deltas carry "index"; Google's
    OpenAI-compatible API sends each parallel call whole, in its own chunk, without one. Read
    as index 0, two calls merged into '{"city":"Paris"}{"city":"Tokyo"}' (2026-12-09). Without
    an index, a new id starts the next call and a delta with no id continues the last one."""

    def __init__(self):
        self.ids: dict[str, int] = {}
        self.last = -1

    def index(self, tc: dict, position: int = 0) -> int:
        if isinstance(tc.get("index"), int):
            i = tc["index"]
        elif tc.get("id"):
            i = self.ids.get(tc["id"])
            if i is None:
                i = self.last + 1 if self.last >= 0 else position
        else:
            i = self.last if self.last >= 0 else position
        if tc.get("id"):
            self.ids.setdefault(tc["id"], i)
        self.last = max(self.last, i)
        return i


class AnthropicStream:
    """Chat completion SSE data objects in, Anthropic Messages SSE events out."""

    def __init__(self, model: str, show_thinking: bool = False):
        self.model = model
        # The provider does not stream the model's thinking: a long think left Claude Desktop on a
        # blank screen for up to 165 s (2026-12-04). While nothing has arrived yet, the keep-alive
        # opens a thinking block and adds a mark every few seconds, so the client shows it thinking.
        self.show_thinking = show_thinking
        self.started = False
        self.open: tuple[str, Any] | None = None
        self.tools: dict[int, dict] = {}
        self.indexer = ToolCallIndex()
        self.index = -1
        self.stop = "end_turn"
        self.usage = {"input_tokens": 0, "output_tokens": 0}
        self.done = False

    def _start(self, msg_id: str = "") -> list[bytes]:
        if self.started:
            return []
        self.started = True
        return [_sse("message_start", {"type": "message_start", "message": {
            "id": "msg_" + (msg_id or uuid.uuid4().hex)[-24:], "type": "message", "role": "assistant", "model": self.model,
            "content": [], "stop_reason": None, "stop_sequence": None, "usage": {**self.usage, "output_tokens": 0}}})]

    def _close(self) -> list[bytes]:
        if self.open is None:
            return []
        kind, self.open = self.open[0], None
        out = []
        if kind == "thinking":
            # A thinking block ends with its signature; this one is the gateway's own, so it has none
            out.append(_sse("content_block_delta", {"type": "content_block_delta", "index": self.index,
                                                    "delta": {"type": "signature_delta", "signature": ""}}))
        out.append(_sse("content_block_stop", {"type": "content_block_stop", "index": self.index}))
        return out

    def ping(self) -> list[bytes]:
        out = self._start()
        if self.show_thinking and (self.index == -1 or self.open == ("thinking", None)):
            if self.open != ("thinking", None):
                # An empty block, the way the API streams omitted thinking: the client shows its own
                # "Thinking" and counts the seconds. A mark per keep-alive showed as a row of dots,
                # and one "Thinking…" line as "Thinking Thinking…" (Claude Desktop, 2026-12-04).
                self.index += 1
                self.open = ("thinking", None)
                out.append(_sse("content_block_start", {"type": "content_block_start", "index": self.index,
                                                        "content_block": {"type": "thinking", "thinking": "", "signature": ""}}))
        return out + [_sse("ping", {"type": "ping"})]

    def feed(self, obj: dict) -> list[bytes]:
        if obj.get("usage"):
            self.usage = _anthropic_usage(obj)
        out = self._start(str(obj.get("id") or ""))
        if isinstance(obj.get("error"), dict):
            out += self._close()
            err = obj["error"]
            out.append(_sse("error", {"type": "error", "error": {"type": "api_error",
                                                                   "message": str(err.get("message") or err.get("code") or "error")}}))
            self.done = True
            return out
        for ch in obj.get("choices") or []:
            d = ch.get("delta") or {}
            if d.get("content"):
                if self.open != ("text", None):
                    out += self._close()
                    self.index += 1
                    self.open = ("text", None)
                    out.append(_sse("content_block_start", {"type": "content_block_start", "index": self.index,
                                                            "content_block": {"type": "text", "text": ""}}))
                out.append(_sse("content_block_delta", {"type": "content_block_delta", "index": self.index,
                                                        "delta": {"type": "text_delta", "text": d["content"]}}))
            for position, tc in enumerate(d.get("tool_calls") or []):
                fn = tc.get("function") or {}
                # Chat providers can interleave arguments of different calls. A
                # Messages client needs one contiguous, complete block per call.
                call = self.tools.setdefault(self.indexer.index(tc, position), {"id": None, "name": "", "args": []})
                if tc.get("id"):
                    call["id"] = tc["id"]
                if fn.get("name") and fn["name"] != call["name"]:
                    call["name"] += fn["name"]
                if fn.get("arguments"):
                    call["args"].append(fn["arguments"])
                self.stop = "tool_use"
            if ch.get("finish_reason"):
                mapped = _STOP_TO_ANTHROPIC.get(ch["finish_reason"], "end_turn")
                # A tool call cut at max_tokens is incomplete JSON: Claude Code handles max_tokens, not a broken tool_use
                self.stop = mapped if mapped == "max_tokens" else ("tool_use" if self.stop == "tool_use" else mapped)
        return out

    def finish(self) -> list[bytes]:
        if self.done:
            return []
        self.done = True
        out = self._start() + self._close()
        if self.stop != "max_tokens":
            calls = [(c["id"] or _id("toolu"), c["name"], "".join(c["args"]) or "{}") for c in self.tools.values()]
            for _, name, args in calls:
                try:
                    valid = name and isinstance(json.loads(args), dict)
                except ValueError:
                    valid = False
                if not valid:
                    return out + [_sse("error", {"type": "error", "error": {
                        "type": "api_error", "message": "The model returned incomplete tool arguments."}})]
            for ident, name, args in calls:
                self.index += 1
                out.extend([
                    _sse("content_block_start", {"type": "content_block_start", "index": self.index,
                                                 "content_block": {"type": "tool_use", "id": ident, "name": name, "input": {}}}),
                    _sse("content_block_delta", {"type": "content_block_delta", "index": self.index,
                                                 "delta": {"type": "input_json_delta", "partial_json": args}}),
                    _sse("content_block_stop", {"type": "content_block_stop", "index": self.index}),
                ])
        out.append(_sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": self.stop, "stop_sequence": None},
                                          "usage": self.usage}))
        out.append(_sse("message_stop", {"type": "message_stop"}))
        return out


_CONTEXT_NUMBERS = re.compile(r"maximum context length is (\d+) tokens, but the request needs about (\d+) tokens")


def anthropic_error(status: int, message: str, code: str | None = None) -> dict:
    if code == "context_length_exceeded" and (m := _CONTEXT_NUMBERS.search(message)):
        # Claude Code recognises an over-long prompt only by Anthropic's own wording and then
        # compacts the conversation and retries; any other text just ends the session.
        message = f"prompt is too long: {m.group(2)} tokens > {m.group(1)} maximum"
    kind = {400: "invalid_request_error", 401: "authentication_error", 402: "billing_error", 403: "permission_error",
            404: "not_found_error", 413: "request_too_large", 429: "rate_limit_error", 529: "overloaded_error"}.get(
        status, "api_error" if status >= 500 else "invalid_request_error")
    return {"type": "error", "error": {"type": kind, "message": message}}


# =============================================================================================
# OpenAI Responses
# =============================================================================================
class ToolNames(set):
    """The chat names of `custom` (free-text input) tools, plus `namespaces`: chat name ->
    (namespace, name) for tools Codex sent inside a namespace, so a call goes back to Codex
    under its own namespace."""

    def __init__(self, names=()):
        super().__init__(names)
        self.namespaces: dict[str, tuple[str, str]] = {}


_CHAT_NAME_BAD = re.compile(r"[^A-Za-z0-9_-]")


def _chat_tool_name(namespace: str | None, name: str) -> str:
    """Codex's "functions" namespace holds top-level tools: bare names. Any other namespace
    (mcp__node_repl, collaboration, ...) is prefixed, since two namespaces can both have a "js".
    Chat tool names allow [A-Za-z0-9_-] and 64 characters."""
    if not namespace or namespace == "functions":
        return name
    full = _CHAT_NAME_BAD.sub("_", f"{namespace}__{name}")
    if len(full) <= 64:
        return full
    return full[:55] + "_" + hashlib.sha1(full.encode()).hexdigest()[:8]


def _flat_tools(tools, namespace: str | None = None):
    """(namespace, tool) for every tool, namespaces unwrapped at any depth."""
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "namespace" and isinstance(t.get("tools"), list):
            yield from _flat_tools(t["tools"], t.get("name") or namespace)
        else:
            yield namespace, t


def responses_to_chat(body: dict) -> tuple[dict, set[str]]:
    """Returns the chat body and the names of `custom` (free-text input) tools (a ToolNames).

    Codex sends tools at the top level and, in code mode (gpt-6.x, 2026-12), also as an
    "additional_tools" input item, grouped in namespaces. Both are read: before, a Codex
    session on gpt-6.1-sol reached the model with no tools at all ("I can't write files")."""
    if body.get("previous_response_id"):
        raise BadRequest("previous_response_id is not supported: send the whole conversation in `input` (store=false).")
    out: list[dict] = []
    if body.get("instructions"):
        out.append({"role": "system", "content": str(body["instructions"])})
    items = body.get("input")
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    if not isinstance(items, list) or not items:
        raise BadRequest("`input` must be a string or a non-empty list.")
    if _native_compaction(items) or _native_compaction(body.get("context_management")):
        raise BadRequest(_CLIENT_COMPACTION)
    declared = list(_flat_tools(body.get("tools")))
    for it in items:
        if isinstance(it, dict) and it.get("type") == "additional_tools":
            declared += list(_flat_tools(it.get("tools")))
    custom = ToolNames(_chat_tool_name(ns, t["name"]) for ns, t in declared
                       if t.get("type") == "custom" and t.get("name"))
    for ns, t in declared:
        if t.get("name") and ns and ns != "functions":
            custom.namespaces[_chat_tool_name(ns, t["name"])] = (ns, t["name"])

    def assistant_with_calls() -> dict:
        if out and out[-1]["role"] == "assistant" and "tool_calls" in out[-1]:
            return out[-1]
        if out and out[-1]["role"] == "assistant" and "tool_calls" not in out[-1]:
            out[-1]["tool_calls"] = []
            return out[-1]
        out.append({"role": "assistant", "content": None, "tool_calls": []})
        return out[-1]

    for it in items:
        if not isinstance(it, dict):
            continue
        t = it.get("type") or ("message" if it.get("role") else None)
        if t == "message":
            role = str(it.get("role") or "")
            role = "system" if role == "developer" else role
            if role not in ("system", "user", "assistant"):
                continue
            content = it.get("content")
            if isinstance(content, str) or role != "user":
                out.append({"role": role, "content": _text_of(content)})
                continue
            parts = []
            for p in content or []:
                pt = p.get("type") if isinstance(p, dict) else None
                if pt in ("input_text", "output_text", "text"):
                    parts.append({"type": "text", "text": str(p.get("text") or "")})
                elif pt == "input_image" and isinstance(p.get("image_url"), str):
                    parts.append({"type": "image_url", "image_url": {"url": p["image_url"]}})
            if parts:
                only_text = all(x["type"] == "text" for x in parts)
                out.append({"role": "user", "content": "\n".join(x["text"] for x in parts) if only_text else parts})
        elif t in ("function_call", "custom_tool_call"):
            args = it.get("arguments") if t == "function_call" else json.dumps({"input": it.get("input") or ""}, ensure_ascii=False)
            name = _chat_tool_name(it.get("namespace"), str(it.get("name") or ""))
            assistant_with_calls()["tool_calls"].append({"id": str(it.get("call_id") or it.get("id") or _id("call")), "type": "function",
                                                         "function": {"name": name, "arguments": args or "{}"}})
        elif t in ("function_call_output", "custom_tool_call_output"):
            output = blocks = it.get("output")
            if not isinstance(output, str):
                output = _text_of(output) if isinstance(output, list) else json.dumps(output, ensure_ascii=False)
            if not it.get("call_id"):
                # Codex desktop adds results of its own app tools with no call (Companion Page
                # snapshots: codex_apps_open_page, namespace "agent"). As a tool message with
                # tool_call_id "" ChatGPT refused the whole conversation ("Invalid
                # 'input[236].call_id': empty string", 2026-12-09) and the route went resting.
                out.append({"role": "user", "content": f"[{it.get('name') or 'tool'} result]\n{output or ''}"})
                continue
            out.append({"role": "tool", "tool_call_id": str(it.get("call_id")), "content": _tool_content(output or "", blocks)})
        # reasoning items and server tools (web_search_call, local_shell_call...) are not forwarded
    chat: dict = {"model": body.get("model"), "messages": out, "stream": bool(body.get("stream"))}
    if body.get("max_output_tokens") is not None:
        chat["max_tokens"] = body["max_output_tokens"]
    for k in ("temperature", "top_p", "parallel_tool_calls", "prompt_cache_key", "prompt_cache_retention"):
        if body.get(k) is not None:
            chat[k] = body[k]
    effort = (body.get("reasoning") or {}).get("effort") if isinstance(body.get("reasoning"), dict) else None
    if effort:
        chat["reasoning_effort"] = {"minimal": "low", "xhigh": "high"}.get(effort, effort)
    tools = []
    seen: set[str] = set()
    for ns, t in declared:
        if not t.get("name") or t.get("type") not in ("function", "custom"):
            continue      # web_search and other server tools are not forwarded
        name = _chat_tool_name(ns, t["name"])
        if name in seen:
            continue
        seen.add(name)
        if t.get("type") == "function":
            tools.append({"type": "function", "function": {"name": name, "description": t.get("description") or "",
                                                           "parameters": t.get("parameters") or {"type": "object", "properties": {}}}})
        else:
            # Free-text tools (Codex's apply_patch, code mode's exec): one string argument carries
            # the text. The grammar goes into the description: without it DeepSeek and Gemini
            # wrote unified diffs ("--- /dev/null") instead of "*** Begin Patch".
            description = t.get("description") or ""
            fmt = t.get("format") if isinstance(t.get("format"), dict) else {}
            if fmt.get("type") == "grammar" and fmt.get("definition"):
                description += f"\n\nThe input must match this {fmt.get('syntax') or ''} grammar:\n{fmt['definition']}"
            tools.append({"type": "function", "function": {"name": name, "description": description,
                                                           "parameters": {"type": "object", "properties": {
                                                               "input": {"type": "string", "description": "The complete input text for the tool."}},
                                                               "required": ["input"]}}})
    if tools:
        chat["tools"] = tools
        tc = body.get("tool_choice")
        if tc in ("auto", "required", "none"):
            chat["tool_choice"] = tc
        elif isinstance(tc, dict) and tc.get("name"):
            chat["tool_choice"] = {"type": "function", "function": {"name": tc["name"]}}
    if chat["stream"]:
        chat["stream_options"] = {"include_usage": True}
    return chat, custom


def _call_item(call_id: str, name: str, args: str, custom: set[str], status: str = "completed") -> dict:
    """name is the chat name; a namespaced tool goes back as its own name plus "namespace"."""
    if name in custom:
        try:
            text = json.loads(args or "{}").get("input", "")
        except (ValueError, AttributeError):
            text = args or ""
        item = {"type": "custom_tool_call", "id": _id("ctc"), "call_id": call_id, "name": name, "input": text, "status": status}
    else:
        item = {"type": "function_call", "id": _id("fc"), "call_id": call_id, "name": name, "arguments": args or "{}", "status": status}
    owner = getattr(custom, "namespaces", {}).get(name)
    if owner:
        item["namespace"], item["name"] = owner
    return item


def _response_shell(resp_id: str, model: str, status: str, output: list, usage: tuple[int, int] | None, created: int,
                    cache: dict | None = None) -> dict:
    r = {"id": resp_id, "object": "response", "created_at": created, "status": status, "model": model,
         "output": output, "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "error": None,
         "incomplete_details": None}
    if usage is not None:
        cache = cache or {}
        details = {"cached_tokens": cache.get("prompt_cache_read_tokens", 0)}
        if "prompt_cache_write_tokens" in cache:
            details["cache_write_tokens"] = cache["prompt_cache_write_tokens"]
        r["usage"] = {"input_tokens": usage[0], "input_tokens_details": details,
                      "output_tokens": usage[1], "output_tokens_details": {"reasoning_tokens": 0},
                      "total_tokens": usage[0] + usage[1]}
    return r


def chat_to_responses(chat: dict, model: str, custom: set[str]) -> dict:
    choice = (chat.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    cut = choice.get("finish_reason") == "length"
    output: list[dict] = []
    if msg.get("content"):
        output.append({"type": "message", "id": _id("msg"), "status": "completed", "role": "assistant",
                       "content": [{"type": "output_text", "text": msg["content"], "annotations": []}]})
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        output.append(_call_item(call.get("id") or _id("call"), fn.get("name") or "", fn.get("arguments") or "{}", custom,
                                 status="incomplete" if cut else "completed"))
    shell = _response_shell("resp_" + str(chat.get("id") or uuid.uuid4().hex)[-24:], model,
                            "incomplete" if cut else "completed", output, _usage(chat), int(chat.get("created") or time.time()),
                            prompt_cache.usage_metrics(chat))
    if cut:
        shell["incomplete_details"] = {"reason": "max_output_tokens"}
    return shell


class ResponsesStream:
    """Chat completion SSE data objects in, OpenAI Responses SSE events out."""

    def __init__(self, model: str, custom: set[str]):
        self.model, self.custom = model, custom
        self.resp_id = _id("resp")
        self.created = int(time.time())
        self.seq = 0
        self.started = False
        self.output: list[dict] = []
        self.text_item: dict | None = None
        self.calls: dict[int, dict] = {}       # chat tool index -> {"item", "output_index", "args", "name"}
        self.indexer = ToolCallIndex()
        self.usage = (0, 0)
        self.cache = {}
        self.cut = False                       # finish_reason "length": the answer hit max_output_tokens
        self.done = False

    def _ev(self, kind: str, **data) -> bytes:
        self.seq += 1
        return _sse(kind, {"type": kind, "sequence_number": self.seq, **data})

    def _start(self) -> list[bytes]:
        if self.started:
            return []
        self.started = True
        shell = _response_shell(self.resp_id, self.model, "in_progress", [], None, self.created)
        return [self._ev("response.created", response=shell), self._ev("response.in_progress", response=shell)]

    def ping(self) -> list[bytes]:
        # The Responses stream has no ping event; an SSE comment keeps proxies and the client from timing out
        return self._start() + [b": keepalive\n\n"]

    def progress(self) -> list[bytes]:
        """A keep-alive that is an event: Codex ends a stream that sends no event for 5 minutes, and an
        SSE comment is not one. Used while the gateway waits minutes for a clip (app/media_tools.py)."""
        if not self.started:
            return self._start()
        return [self._ev("response.in_progress", response=_response_shell(
            self.resp_id, self.model, "in_progress", [], None, self.created))]

    def add_items(self, items: list[dict]) -> list[bytes]:
        """Finished output items the gateway made itself (an image_generation_call), in front of the answer."""
        out = self._start()
        for item in items:
            self.output.append(item)
            idx = len(self.output) - 1
            out.append(self._ev("response.output_item.added", output_index=idx,
                                item={**{k: v for k, v in item.items() if k != "result"}, "status": "in_progress"}))
            out.append(self._ev("response.output_item.done", output_index=idx, item=item))
        return out

    def _close_text(self) -> list[bytes]:
        if not self.text_item:
            return []
        item, self.text_item = self.text_item, None
        text = item["content"][0]["text"]
        idx = self.output.index(item)
        item["status"] = "completed"
        return [self._ev("response.output_text.done", item_id=item["id"], output_index=idx, content_index=0, text=text),
                self._ev("response.content_part.done", item_id=item["id"], output_index=idx, content_index=0,
                         part={"type": "output_text", "text": text, "annotations": []}),
                self._ev("response.output_item.done", output_index=idx, item=item)]

    def feed(self, obj: dict) -> list[bytes]:
        out = self._start()
        if isinstance(obj.get("error"), dict):
            err = obj["error"]
            shell = _response_shell(self.resp_id, self.model, "failed", self.output, self.usage, self.created, self.cache)
            shell["error"] = {"code": str(err.get("code") or "server_error"), "message": str(err.get("message") or "error")}
            out.append(self._ev("response.failed", response=shell))
            self.done = True
            return out
        if obj.get("usage"):
            self.usage = _usage(obj)
            self.cache = prompt_cache.usage_metrics(obj)
        for ch in obj.get("choices") or []:
            d = ch.get("delta") or {}
            if d.get("content"):
                if not self.text_item:
                    self.text_item = {"type": "message", "id": _id("msg"), "status": "in_progress", "role": "assistant",
                                      "content": [{"type": "output_text", "text": "", "annotations": []}]}
                    self.output.append(self.text_item)
                    idx = len(self.output) - 1
                    out.append(self._ev("response.output_item.added", output_index=idx,
                                        item={**self.text_item, "content": []}))
                    out.append(self._ev("response.content_part.added", item_id=self.text_item["id"], output_index=idx,
                                        content_index=0, part={"type": "output_text", "text": "", "annotations": []}))
                self.text_item["content"][0]["text"] += d["content"]
                out.append(self._ev("response.output_text.delta", item_id=self.text_item["id"],
                                    output_index=self.output.index(self.text_item), content_index=0, delta=d["content"]))
            for tc in d.get("tool_calls") or []:
                i = self.indexer.index(tc)
                fn = tc.get("function") or {}
                if i not in self.calls:
                    out += self._close_text()
                    item = _call_item(tc.get("id") or _id("call"), fn.get("name") or "", "", self.custom, status="in_progress")
                    self.output.append(item)
                    self.calls[i] = {"item": item, "output_index": len(self.output) - 1, "args": "", "name": fn.get("name") or ""}
                    out.append(self._ev("response.output_item.added", output_index=len(self.output) - 1, item=item))
                if fn.get("arguments"):
                    self.calls[i]["args"] += fn["arguments"]
                    if self.calls[i]["item"]["type"] == "function_call":
                        out.append(self._ev("response.function_call_arguments.delta", item_id=self.calls[i]["item"]["id"],
                                            output_index=self.calls[i]["output_index"], delta=fn["arguments"]))
            if ch.get("finish_reason") == "length":
                self.cut = True
        return out

    def finish(self) -> list[bytes]:
        if self.done:
            return []
        self.done = True
        out = self._start() + self._close_text()
        for c in self.calls.values():
            done = _call_item(c["item"]["call_id"], c["name"], c["args"], self.custom,
                              status="incomplete" if self.cut else "completed")
            done["id"] = c["item"]["id"]
            self.output[c["output_index"]] = done
            if self.cut:
                continue
            if done["type"] == "function_call":
                out.append(self._ev("response.function_call_arguments.done", item_id=done["id"],
                                    output_index=c["output_index"], arguments=done["arguments"]))
            else:
                out.append(self._ev("response.custom_tool_call_input.done", item_id=done["id"],
                                    output_index=c["output_index"], input=done["input"]))
            out.append(self._ev("response.output_item.done", output_index=c["output_index"], item=done))
        if self.cut:
            # Not "completed": an answer cut at the token limit (often only reasoning, no output at all)
            # used to look finished, and Codex ended the turn with nothing done.
            shell = _response_shell(self.resp_id, self.model, "incomplete", self.output, self.usage, self.created, self.cache)
            shell["incomplete_details"] = {"reason": "max_output_tokens"}
            out.append(self._ev("response.incomplete", response=shell))
            return out
        out.append(self._ev("response.completed", response=_response_shell(
            self.resp_id, self.model, "completed", self.output, self.usage, self.created, self.cache)))
        return out


def chat_as_chunk(chat: dict) -> dict:
    """A finished chat completion as one stream chunk, for a stream converter: an answer put together
    first (gateway tool turns) still goes out as the stream the client asked for."""
    choice = (chat.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    delta: dict = {"role": "assistant"}
    if msg.get("content"):
        delta["content"] = msg["content"]
    if msg.get("tool_calls"):
        delta["tool_calls"] = [{"index": i, "id": c.get("id") or _id("call"), "type": "function",
                                "function": {"name": (c.get("function") or {}).get("name") or "",
                                             "arguments": (c.get("function") or {}).get("arguments") or "{}"}}
                               for i, c in enumerate(msg["tool_calls"])]
    return {"id": chat.get("id"), "object": "chat.completion.chunk", "model": chat.get("model"),
            "choices": [{"index": 0, "delta": delta, "finish_reason": choice.get("finish_reason") or "stop"}],
            "usage": chat.get("usage")}


def responses_error(status: int, message: str, code: str) -> dict:
    return {"error": {"message": message, "type": "invalid_request_error" if status < 500 else "server_error",
                      "code": code, "param": None}}


# =============================================================================================
# chat completions SSE reader
# =============================================================================================
async def read_chat_sse(chunks) -> AsyncIterator[tuple[str, Any]]:
    """Yield ("data", dict) / ("done", None) / ("keepalive", None) from a chat SSE byte stream."""
    buf = b""
    async for chunk in chunks:
        buf += chunk if isinstance(chunk, bytes) else chunk.encode()
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if not line:
                continue
            if line.startswith(b":"):
                yield "keepalive", None
                continue
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                yield "done", None
                continue
            try:
                obj = json.loads(payload)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield "data", obj
