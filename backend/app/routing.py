"""Routing policy: preserve privacy, capabilities and the requested price ceiling."""
from __future__ import annotations

import re

from . import catalog


# Only unambiguous read/open/list turns qualify for optional speed routing.
# Planning, mutations, follow-ups and explicit reasoning keep their model.
_TOOL_COMPLEX_HINTS = (
    "plan", "planning", "analyze", "analyse", "debug", "refactor", "architecture",
    "design", "compare", "explain why", "implement", "implementation", "build",
    "write code", "create an app", "tahlil", "reja", "arxitektura", "taqqosla",
    "план", "анализ", "отлад", "архитект", "сравни",
)
_TOOL_SPEED_ORDER = {"qwen": 0, "gemini": 1, "chatgpt": 2, "deepseek": 3}
# A short prompt is not evidence of a simple task ("davom et", "fix it").
# Only recognize one small read/open/list operation with a literal target.
_TOOL_SIMPLE = re.compile(
    r"(?:please\s+)?(?:open|read|show|list|cat|ls)\s+(?:the\s+)?"
    r"(?:file\s+)?[\w./~:\\-]+(?:\s+(?:directory|folder|contents))?"
    r"|(?:открой|прочитай|покажи)\s+(?:файл\s+)?[\w./~:\\-]+"
    r"|[\w./~:\\-]+\s+(?:faylini\s+)?(?:och|ochib ber|o'qi|o'qib ber|ko'rsat)",
    re.I,
)

# qwen3-coder:30b is the right local model for code and agent turns, but it is
# needlessly slow for a short greeting or a one-line factual answer. Keep those
# turns on the smaller Sable 2.0 model while preserving Sable 3.0 for code,
# attachments, tools, and explicit reasoning. This is an internal capacity
# route: billing and the public model name remain the requested model.
_LOCAL_FAST_MAX_CHARS = 1200
_LOCAL_COMPLEX_HINTS = _TOOL_COMPLEX_HINTS + (
    "code", "kod", "script", "function", "class", "python", "javascript",
    "stack trace", "error", "ошиб", "код", "скрипт",
)


IMAGE_ENDPOINTS = ("images/generations", "images/edits")


def compatible(source, target, endpoint="chat/completions"):
    if not target or not target.get("enabled") or source["id"] == target["id"]:
        return False
    if catalog.processing_class(source) == "private" and catalog.processing_class(target) != "private":
        return False
    if endpoint != "chat/completions" and target["provider"] != source["provider"]:
        # Pictures may move between the browser cluster and OR in either direction (shared load,
        # overflow, failures); every other non-chat endpoint stays on its own provider.
        # The picture model on a free allowance and OR's picture row stand in for each other too.
        free = catalog.FREE_IMAGE_UPSTREAM in (source.get("upstream_name"), target.get("upstream_name"))
        pair = {source["provider"], target["provider"]}
        if not (endpoint in IMAGE_ENDPOINTS and (pair == {"cluster", "omni"} or (free and pair == {"external", "omni"}))):
            return False
    return True


def local_speed_target(source, target, body):
    """Use Sable 2.0 for tiny text-only Sable 3.0 turns.

    The route is deliberately conservative. A continuation, code task, tool
    turn, attachment, or requested reasoning level must stay on the coder
    model; only a short plain-text request is eligible.
    """
    if (not source or not target or source.get("id") != "sable-3.0"
            or target.get("id") != "sable-2.0"
            or source.get("provider") != "local" or target.get("provider") != "local"
            or not target.get("enabled") or not compatible(source, target)):
        return None
    if body.get("tools") or body.get("tool_choice") not in (None, "auto"):
        return None
    response_format = body.get("response_format") or {}
    if isinstance(response_format, dict) and response_format.get("type") in ("json_object", "json_schema"):
        return None
    if any(k in body for k in ("think", "reasoning")) or str(body.get("reasoning_effort") or "").lower() in {"medium", "high", "xhigh"}:
        return None
    messages = body.get("messages") or []
    if any(not isinstance(m, dict) or m.get("role") == "tool" or m.get("tool_calls") for m in messages):
        return None
    current = ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content") or ""
            if not isinstance(content, str):
                return None
            current = content.strip()
            break
    if not current or len(current) > _LOCAL_FAST_MAX_CHARS or "```" in current:
        return None
    low = current.lower()
    if any(hint in low for hint in _LOCAL_COMPLEX_HINTS):
        return None
    return target, {"route_reason": "local_speed", "prompt_chars": len(current), "source_model": source["id"]}


def price_ceiling(source, target):
    return tuple(min(source[k], target[k]) for k in ("price_in_per_1m", "price_out_per_1m"))


def text_profile(body):
    """Use the actual composer and adapter limits, without fetching/uploading files.

    Attachment routing remains on the requested provider: inspecting files here
    would download them twice, and Qwen's wider text field cannot accept files.
    The API image includes cluster code for this pure metadata/composition path;
    it never starts a browser or imports the cluster server.
    """
    from cluster import compose, tools, reasoning, output_format, settings as cfg
    flat = []
    for message in body.get("messages", []):
        if not isinstance(message, dict):
            return None
        content = message.get("content") or ""
        if isinstance(content, list):
            if message.get("role") == "tool":   # a browser model gets a note instead (tool_images)
                content = [p for p in content if not isinstance(p, dict) or p.get("type") != "image_url"]
            if any(not isinstance(p, dict) or p.get("type") != "text" for p in content):
                return None
            content = "\n".join(str(p.get("text") or "") for p in content)
        if not isinstance(content, str):
            return None
        if content or message.get("tool_calls") or message.get("role") == "tool":
            flat.append({**message, "content": content})
    offered = body.get("tools") or []
    prompt = compose.compile_prompt(flat, tools_instruction=tools.build_instruction(offered, body.get("tool_choice", "auto")) if offered else "")
    tool_names = [str((t.get("function") or t).get("name")) for t in offered if (t.get("function") or t).get("name")]
    hint = tools.dispatch_hint(tool_names, body.get("tool_choice", "auto"))
    if hint:
        prompt += "\n\n" + hint
    spec = output_format.parse(body.get("response_format"))
    if spec.is_json:
        prompt += "\n\n" + output_format.instruction(spec)
    elif (not offered and not (body.get("stream") and cfg.LIVE_STREAM) and cfg.REASONING_YAML
          and (body.get("reasoning_effort") or "").lower() not in ("none", "minimal", "low")
          and reasoning.should_use(prompt, cfg.REASONING_MIN_CHARS)):
        prompt += "\n\n" + reasoning.INSTRUCTION
    current = next((m["content"] for m in reversed(flat) if m.get("role") == "user"), "")
    return len(prompt), bool(offered), compose.wants_image(current)


def _simple_tool_request(body, profile) -> bool:
    if not profile or not profile[1] or profile[2]:
        return False
    if body.get("tool_choice") == "none":
        return False
    if (str(body.get("reasoning_effort") or "").lower() in ("medium", "high", "xhigh")
            or body.get("think") is True or body.get("reasoning")):
        return False
    offered = body.get("tools") or []
    if len(offered) > 16:
        return False
    current = ""
    for message in reversed(body.get("messages") or []):
        # Keep one agent task on its requested route after tools have started.
        if isinstance(message, dict) and (message.get("role") == "tool" or message.get("tool_calls")):
            return False
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content") or ""
            if isinstance(content, str):
                current = content
            elif isinstance(content, list):
                current = " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
            break
    current = current.strip().rstrip(".!?").translate({ord(c): "'" for c in "‘’ʻʼ`"})
    low = current.lower()
    return (0 < len(current) <= 300
            and "```" not in current
            and not any(hint in low for hint in _TOOL_COMPLEX_HINTS)
            and _TOOL_SIMPLE.fullmatch(current) is not None)


def tool_target(source, candidates, body):
    """Pick a no-thinking cluster model by configured priority for a simple tool turn.

    The public model and price remain those requested by the client. This is a
    capacity route like ``size_target``: it only changes the internal upstream
    when the candidate accepts the composed prompt and supports tools.
    """
    if source.get("provider") != "cluster":
        return None
    try:
        profile = text_profile(body)
    except (ValueError, TypeError, AttributeError):
        return None
    if not _simple_tool_request(body, profile):
        return None
    chars = profile[0]
    from cluster.adapters import get_adapter
    eligible = []
    for target in candidates:
        if not target.get("enabled") or target.get("provider") != "cluster":
            continue
        if target.get("route_health") == "down" or target.get("allow_thinking", 1):
            continue
        if target["id"] != source["id"] and not compatible(source, target):
            continue
        try:
            adapter = get_adapter(target.get("upstream_name"))
            capacity = getattr(adapter, "MAX_INPUT_CHARS", 0)
            has_tools = bool(adapter and adapter.caps.tool_calling)
        except (AttributeError, TypeError, ValueError):
            continue
        if not has_tools or (capacity and capacity < chars):
            continue
        upstream = (target.get("upstream_name") or "").lower()
        eligible.append((int(bool(target.get("allow_thinking", 1))),
                         _TOOL_SPEED_ORDER.get(upstream, 99),
                         target.get("price_in_per_1m", 0) + target.get("price_out_per_1m", 0),
                         target["id"], target))
    if not eligible:
        return None
    chosen = min(eligible, key=lambda item: item[:4])[4]
    if chosen["id"] == source["id"]:
        return None
    return chosen, {"route_reason": "tool_speed", "prompt_chars": chars,
                    "tool_speed": True, "source_model": source["id"]}


def size_target(source, candidates, body):
    if source["provider"] != "cluster":
        return None
    from cluster.adapters import get_adapter
    adapter = get_adapter(source["upstream_name"])
    limit = getattr(adapter, "MAX_INPUT_CHARS", 0)
    if not limit:
        return None
    try:
        profile = text_profile(body)
    except (ValueError, TypeError, AttributeError):
        # Malformed messages/tools/formats still get the cluster's normal
        # validation error; optional routing must not turn them into a 500.
        return None
    if profile is None or profile[0] <= limit:
        return None
    chars, needs_tools, wants_images = profile
    if wants_images:
        # Input-field size is not an image model selection policy.
        return None
    needs_images = wants_images and adapter.caps.image_gen
    eligible = []
    for target in candidates:
        if target["provider"] != "cluster" or not compatible(source, target):
            continue
        dest = get_adapter(target["upstream_name"])
        capacity = getattr(dest, "MAX_INPUT_CHARS", 0)
        if (capacity >= chars and (not needs_tools or dest.caps.tool_calling)
                and (not needs_images or dest.caps.image_gen)):
            eligible.append((capacity, target["price_in_per_1m"] + target["price_out_per_1m"], target["id"], target))
    if not eligible:
        return None
    chosen = min(eligible, key=lambda item: item[:3])[3]
    return chosen, {"route_reason": "input_size", "prompt_chars": chars, "source_input_limit": limit}
