"""Request hints and measured input-token reuse for provider-side prompt caches."""
from __future__ import annotations

import hashlib
import json

AGENT_CLIENTS = frozenset({"opencode", "claude", "codex"})
COUNT_LIMIT = 100_000_000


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


def apply_hints(payload, mode, key_id, effective_route, client):
    """Only advertise supported hints and keep routing keys in a per-key namespace."""
    key = payload.pop("prompt_cache_key", None)
    retention = payload.pop("prompt_cache_retention", None)
    if mode == "openai":
        if isinstance(key, str) and 0 < len(key) <= 256:
            material = json.dumps([key_id, effective_route, client, key], ensure_ascii=True)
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
