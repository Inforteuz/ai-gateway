"""Pictures inside tool results (a screenshot tool, Claude Code's Read of a .png).

Until 2026-12-21 the protocol translation kept only the text of a tool result, so an agent that
took a screenshot was told it had one and saw nothing: Opus 5 answered "I cannot see the
screenshot" and tried again and again. Such pictures now stay in the `tool` message as
`image_url` parts, and `place` puts them where the chosen model can use them.

Measured on 2026-12-21 with a random number drawn in the picture: in a `user` message right after
the tool results all six tested sources read it (Claude, Kimi Code, ChatGPT, MaxAI). Left in the
`tool` message ChatGPT's source answers 400 and MaxAI ignores it.

Unlike a picture the user attached, one from a tool never decides which model may answer: a model
that cannot see gets a short note in its place, and the agent's session goes on.
"""
from __future__ import annotations

from . import catalog

IMAGE_PARTS = ("image_url", "input_image")
# Claude takes at most 100 pictures in a request and stricter sizes above 20. An agent's old
# screenshots are dropped first, STEP at a time: dropping one per turn would change the
# conversation's start on every request and lose the provider's prompt cache.
KEEP = 20
STEP = 10
BLIND = "[The tool returned an image here. You cannot see images: say so if the task depends on it.]"
OLD = "[An earlier image from this tool was removed to save space. Call the tool again to see it.]"


def _is_image(part) -> bool:
    return isinstance(part, dict) and part.get("type") in IMAGE_PARTS


def _images(message) -> list[dict]:
    if not isinstance(message, dict) or message.get("role") != "tool" or not isinstance(message.get("content"), list):
        return []
    return [p for p in message["content"] if _is_image(p)]


def count(body: dict) -> int:
    messages = body.get("messages")
    return sum(len(_images(m)) for m in messages) if isinstance(messages, list) else 0


def visible_to(model: dict) -> bool:
    """Whether this route can look at a tool's picture. Browser models are left out: every picture
    would be uploaded to a web chat again on each turn of the agent."""
    if model.get("provider") not in ("omni", "pool"):
        return False
    return catalog.supports_vision(model) or str(model.get("upstream_name") or "").startswith("kimi-coding/")


def _with_text(message: dict, notes: list[str]) -> dict:
    """The tool message without its pictures; a plain string unless a part carries a cache mark."""
    parts = [p for p in message["content"] if not _is_image(p)] + [{"type": "text", "text": n} for n in notes]
    if any(not isinstance(p, dict) or p.get("type") != "text" or "cache_control" in p for p in parts):
        return {**message, "content": parts}
    return {**message, "content": "\n".join(t for p in parts if (t := str(p.get("text") or "")))}


def place(messages, visible: bool):
    """The same messages with tool pictures moved to a user turn after the tool results, or
    replaced by a note. The caller's list is not modified."""
    if not isinstance(messages, list):
        return messages
    total = sum(len(_images(m)) for m in messages)
    if not total:
        return messages
    drop = -(-(total - KEEP) // STEP) * STEP if total > KEEP else 0
    out: list = []
    waiting: list[dict] = []
    seen = 0

    def flush(message=None):
        """Adds the waiting pictures, in front of the user's own words when a user turn follows."""
        nonlocal waiting
        if waiting and isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            own = content if isinstance(content, list) else [{"type": "text", "text": content}] if content else []
            message = {**message, "content": waiting + own}
        elif waiting:
            out.append({"role": "user", "content": waiting})
        waiting = []
        if message is not None:
            out.append(message)

    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "tool":
            flush(message)
            continue
        images, notes = _images(message), []
        if not images:
            out.append(message)
            continue
        for image in images:
            seen += 1
            if not visible:
                notes.append(BLIND)
            elif seen <= drop:
                notes.append(OLD)
            else:
                waiting += [{"type": "text", "text": f"[Image returned by tool call {message.get('tool_call_id')}]"}, image]
        out.append(_with_text(message, list(dict.fromkeys(notes))))
    flush()
    return out
