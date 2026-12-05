"""Request hints and measured input-token reuse for provider-side prompt caches."""
from __future__ import annotations

import hashlib
import json

AGENT_CLIENTS = ("opencode", "claude", "codex", "qwen-code", "cursor", "continue", "aider", "goose")
PREFIX_MIN_CHARS = 4096
COUNT_LIMIT = 100_000_000


def is_agent(client, body):
    return client in AGENT_CLIENTS or (bool(body.get("tools")) and body.get("tool_choice") != "none")


def _session_value(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 else None


def session_hint(headers, body, *, agent=False):
    """A stable per-conversation hint. Only its scoped hash goes to a provider."""
    for value in (headers.get("x-sf-session"), body.get("prompt_cache_key")):
        if valid := _session_value(value):
            return valid
    if not agent:
        return None
    for name in ("x-opencode-session", "x-opencode-session-id", "x-claude-code-session-id", "session_id", "session-id"):
        if valid := _session_value(headers.get(name)):
            return valid
    # Tool continuations append turns. The leading instructions and first
    # request remain stable even when a CLI supplies no session identifier.
    prefix = []
    for message in body.get("messages", []):
        if not isinstance(message, dict) or message.get("role") not in ("system", "developer", "user"):
            break
        content = message.get("content")
        if isinstance(content, str):
            prefix.append(content[:PREFIX_MIN_CHARS])
        elif isinstance(content, list):
            prefix.extend(part["text"][:PREFIX_MIN_CHARS] for part in content[:8]
                          if isinstance(part, dict) and isinstance(part.get("text"), str))
        if message["role"] == "user" or len(prefix) >= 8:
            break
    if not any(prefix):
        return None
    return "prefix:" + hashlib.sha256(json.dumps(prefix, ensure_ascii=True).encode()).hexdigest()


def cache_control(value):
    if not isinstance(value, dict) or value.get("type") != "ephemeral":
        return None
    ttl = value.get("ttl")
    if ttl not in (None, "5m", "1h"):
        return None
    return {"type": "ephemeral", **({"ttl": ttl} if ttl else {})}


def route_mode(config, model):
    provider = model["provider"]
    if provider not in ("external", "pool", "omni"):
        return None
    route = f"{provider}:{model['upstream_name']}"
    if route in config.prompt_cache_openai_routes:
        return "openai"
    if route in config.prompt_cache_anthropic_routes:
        return "anthropic"
    return None


def _control(obj, enabled):
    if not isinstance(obj, dict) or "cache_control" not in obj:
        return obj
    clean = {k: v for k, v in obj.items() if k != "cache_control"}
    if enabled and (hint := cache_control(obj["cache_control"])):
        clean["cache_control"] = hint
    return clean


def apply_hints(payload, mode, key_id, effective_route, client, *, session=None, automatic=False):
    """Only advertise supported hints and keep routing keys in a per-key namespace."""
    key = payload.pop("prompt_cache_key", None)
    retention = payload.pop("prompt_cache_retention", None)
    if mode == "openai":
        seed = _session_value(key) or (session if automatic else None)
        if seed:
            material = json.dumps([key_id, effective_route, client, seed], ensure_ascii=True)
            payload["prompt_cache_key"] = hashlib.sha256(material.encode()).hexdigest()
        if retention in ("in_memory", "24h"):
            payload["prompt_cache_retention"] = retention
    anthropic = mode == "anthropic"
    root = _control(payload, anthropic)
    if root is not payload:
        payload.pop("cache_control")
        if "cache_control" in root:
            payload["cache_control"] = root["cache_control"]
    # Transform only protocol-level fields. A tool's JSON Schema can legitimately
    # define an argument named cache_control.
    if isinstance(payload.get("messages"), list):
        messages = []
        for obj in payload["messages"]:
            message = _control(obj, anthropic)
            if isinstance(message, dict):
                for field in ("content", "tool_calls"):
                    entries = message.get(field)
                    if isinstance(entries, list) and any(isinstance(e, dict) and "cache_control" in e for e in entries):
                        message = {**message, field: [_control(e, anthropic) for e in entries]}
            messages.append(message)
        payload["messages"] = messages
    if isinstance(payload.get("tools"), list):
        payload["tools"] = [_control(tool, anthropic) for tool in payload["tools"]]
    if anthropic and automatic:
        _mark_stable_prefix(payload)


def _mark_stable_prefix(payload):
    messages = payload.get("messages") or []
    tools = payload.get("tools")
    tools = tools if isinstance(tools, list) else []
    if "cache_control" in payload or any(isinstance(tool, dict) and "cache_control" in tool for tool in tools):
        return
    system = None
    chars = 0
    for i, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        if "cache_control" in message or any(
            isinstance(p, dict) and "cache_control" in p
            for field in ("content", "tool_calls") if isinstance(message.get(field), list) for p in message[field]
        ):
            return
        # Only the initial system prefix is eligible. Content added by tools
        # on later turns should be cached only when the client requests it.
        if i == 0 and message.get("role") in ("system", "developer") and isinstance(message.get("content"), str):
            chars += len(message["content"])
            system = message
    if chars < PREFIX_MIN_CHARS and tools:
        chars += len(json.dumps(tools, ensure_ascii=False))
    if chars < PREFIX_MIN_CHARS:
        return
    hint = {"type": "ephemeral"}
    if system is not None:
        prefix = {**system, "content": [{"type": "text", "text": system["content"], "cache_control": hint}]}
        payload["messages"] = [prefix, *messages[1:]]
    elif tools and isinstance(tools[-1], dict):
        payload["tools"] = [*tools[:-1], {**tools[-1], "cache_control": hint}]


def _count(value):
    return value if type(value) is int and 0 <= value <= COUNT_LIMIT else None


def usage_metrics(data):
    """Read known provider counters. Cluster answer replay has a separate signal."""
    gateway = data.get("gateway")
    if data.get("cached") is True or (isinstance(gateway, dict) and gateway.get("cache_hit") is True):
        return {}
    usage = data.get("usage")
    if not isinstance(usage, dict) or (total := _count(usage.get("prompt_tokens"))) is None:
        return {}
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    read = next((n for value in (details.get("cached_tokens"), usage.get("cache_read_input_tokens"),
                                 usage.get("prompt_cache_hit_tokens")) if (n := _count(value)) is not None), None)
    written = next((n for value in (details.get("cache_write_tokens"), usage.get("cache_creation_input_tokens"))
                    if (n := _count(value)) is not None), None)
    counters = {}
    if read is not None and read <= total:
        counters["prompt_cache_read_tokens"] = read
    if written is not None and written <= total - (counters.get("prompt_cache_read_tokens") or 0):
        counters["prompt_cache_write_tokens"] = written
    return counters
