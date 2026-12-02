"""Platform name and URLs. Set at install time via .env, never hardcoded."""
from __future__ import annotations

import os
import re

BRAND_NAME = os.getenv("SF_BRAND_NAME", "AI Gateway").strip() or "AI Gateway"
# How the assistant introduces itself ("I am <ASSISTANT_NAME> ...")
ASSISTANT_NAME = os.getenv("SF_ASSISTANT_NAME", "").strip() or BRAND_NAME
SITE_URL = os.getenv("SF_SITE_URL", "").strip().rstrip("/")
API_URL = os.getenv("SF_API_URL", "").strip().rstrip("/")
# UI language used until the visitor picks one: uz | ru | en
DEFAULT_LANG = (os.getenv("SF_DEFAULT_LANG", "uz").strip().lower() or "uz")[:5]


def site_info() -> dict:
    return {"brand_name": BRAND_NAME, "assistant_name": ASSISTANT_NAME,
            "site_url": SITE_URL, "api_url": API_URL, "default_lang": DEFAULT_LANG}


def hostnames() -> str:
    """Hosts allowed for reCAPTCHA, derived from the site and API URLs."""
    from urllib.parse import urlparse
    hosts = [urlparse(u).hostname for u in (SITE_URL, API_URL) if u]
    return ",".join(dict.fromkeys(h for h in hosts if h))


# Local GPU models (Qwen) and the key pool (Gemini) introduce themselves by their real
# names unless told otherwise: "Mening ismim Qwen" in the playground, 2026-11-12. The
# browser cluster has its own persona; these two get this one line in front of the
# client's own system prompt. It only governs identity questions.
IDENTITY_NOTE = (
    f"You are {ASSISTANT_NAME}, the AI assistant of the {BRAND_NAME} platform. If asked who you are, "
    f"what model you are or who made you, say only that you are {ASSISTANT_NAME} from {BRAND_NAME}; "
    "never name the underlying model, its developer or other AI companies. Answer in the user's language, "
    f"for example: \"Men {ASSISTANT_NAME} — {BRAND_NAME} platformasining sun'iy intellekt yordamchisiman.\" / "
    f"\"Я {ASSISTANT_NAME} — ИИ-ассистент платформы {BRAND_NAME}.\" / \"I'm {ASSISTANT_NAME}, the AI assistant of {BRAND_NAME}.\""
)


# Brand-named catalog models (since 2026-11-29) are the real models and say so: Claude
# answers that it is Claude. The owner asked for this after a catalog Claude replied
# "Men AI Collections". Only these families; the economy group and the hidden stand-ins
# keep the platform line, because their name says nothing about the model behind them.
MAKERS = {"claude": "Anthropic", "gpt": "OpenAI", "grok": "xAI", "gemini": "Google", "deepseek": "DeepSeek"}
_BACKUP_SUFFIX = " (zaxira)"


def catalog_identity_note(name: str) -> str:
    return (f"Your name in the {BRAND_NAME} catalog is {name}. "
            f"If asked your name or model, introduce yourself as {name} on {BRAND_NAME}. "
            "Use the user's language. Do not claim to have been made by a particular company "
            "or disclose internal model or routing details.")


def own_identity_note(model: dict) -> str | None:
    """The line a brand-named model introduces itself with, or None for every other model.

    A backup row (`<id>-zaxira`) carries the same family and serves the same model on another
    provider, so it gets the same line; its display name only loses the " (zaxira)" suffix."""
    if model.get("id") in ("claude-fable-5-1", "claude-fable-5-2"):
        return catalog_identity_note(model["display_name"])
    maker = MAKERS.get((model.get("family") or "").lower())
    if not maker:
        return None
    name = (model.get("display_name") or model.get("id") or "").strip()
    if name.endswith(_BACKUP_SUFFIX):
        name = name[: -len(_BACKUP_SUFFIX)].strip()
    return (f"You are {name}, a model made by {maker}, available through the {BRAND_NAME} platform. "
            f"If asked who you are or what model you are, say that you are {name} by {maker}. "
            "Answer in the user's language.")


def with_identity(messages: list, note: str | None = None) -> list:
    """Messages with an identity line (IDENTITY_NOTE by default) merged into the first system
    message (or added as one)."""
    if not isinstance(messages, list):
        return messages
    note = note or IDENTITY_NOTE
    first = messages[0] if messages and isinstance(messages[0], dict) else None
    if first and first.get("role") in ("system", "developer"):
        content = first.get("content")
        if isinstance(content, str):
            return [{**first, "content": f"{note}\n\n{content}"}, *messages[1:]]
        if isinstance(content, list):
            return [{**first, "content": [{"type": "text", "text": note}, *content]}, *messages[1:]]
    return [{"role": "system", "content": note}, *messages]


# The cluster writes its notes for whoever runs it ("Brauzer javob bermayapti — VNC orqali
# tekshiring"). The panel shows only the codes (owner's rule: no infrastructure names in any
# UI text, admin included), so every string from the cluster passes through here: notes,
# summaries and errors. Only whole words change; model ids, ports and codes stay as they are.
_PANEL_WORDS = [
    (re.compile(r"\bVNC\b"), "ekran"),
    (re.compile(r"\b[Bb]rauzer"), "BK"),
    (re.compile(r"\b[Bb]rowser"), "BK"),
    (re.compile(r"\bChrom(e|ium)\b"), "BK"),
]


def panel_text(value):
    """`value` with infrastructure words replaced; dicts and lists are walked, other types kept."""
    if isinstance(value, str):
        for pattern, word in _PANEL_WORDS:
            value = pattern.sub(word, value)
        return re.sub(r"(^|[.!?]\s+)ekran", lambda m: m.group(1) + "Ekran", value)
    if isinstance(value, dict):
        return {k: panel_text(v) for k, v in value.items()}
    if isinstance(value, list):
        return [panel_text(v) for v in value]
    return value
