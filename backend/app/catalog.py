"""Model catalog: the client-facing description (does not reveal the real model name or size)."""
from __future__ import annotations

from typing import Any

from . import billing
from .db import now

REASONING_LEVELS = ["none", "low", "medium", "high"]


def forced_variant(model_id: str) -> str | None:
    """The exact browser variant an alias pins, or None for ordinary models.

    Fable 5.1 and 5.2 are platform aliases answered by the Qwen web chat with
    an exact variant selected. The variant must never be rerouted by capacity
    decisions, so callers keep the requested row for any forced-variant model.
    """
    return _FABLE_VARIANTS.get(model_id)


_FABLE_VARIANTS = {
    "claude-fable-5-1": "Qwen3.8-Max",
    "claude-fable-5-2": "Qwen4-Max",
}


def provision_fable_aliases(db, *, reprice: bool = False, enable: bool = False) -> None:
    """Create or repair the Fable aliases on the Qwen browser route.

    Both aliases are served by the Qwen web chat (provider "cluster") with an
    exact variant pinned by forced_variant. Prices are fixed UZS per million
    tokens: the standard reference tariffs divided by 1.5 at the CBU rate of
    12,017.70 UZS/USD on 2026-11-28, rounded down to whole som.
    """
    aliases = (
        ("claude-fable-5-1", "Claude Fable 5.1", 80_118, 400_590),
        ("claude-fable-5-2", "Claude Fable 5.2", 64_094, 320_472),
    )
    with db.tx() as c:
        for model_id, name, price_in, price_out in aliases:
            c.execute("""INSERT INTO models
                         (id, upstream_name, display_name, family, description, description_ru, description_en,
                          price_in_per_1m, price_out_per_1m, provider, enabled, created_at)
                         VALUES (?, 'qwen', ?, 'claude', ?, ?, ?, ?, ?, 'cluster', ?, ?)
                         ON CONFLICT (id) DO UPDATE SET
                           provider='cluster', upstream_name='qwen', display_name=excluded.display_name,
                           enabled=CASE WHEN ?=1 THEN 1 ELSE models.enabled END,
                           price_in_per_1m=CASE WHEN ?=1 THEN excluded.price_in_per_1m ELSE models.price_in_per_1m END,
                           price_out_per_1m=CASE WHEN ?=1 THEN excluded.price_out_per_1m ELSE models.price_out_per_1m END,
                           ref_price_in_usd=0, ref_price_out_usd=0""",
                      (model_id, name, "AI Collections platformasining model taxallusi.",
                       "Псевдоним модели на платформе AI Collections.", "AI Collections platform model alias.",
                       price_in * billing.MICRO, price_out * billing.MICRO, int(enable), now(),
                       int(enable), int(reprice), int(reprice)))


# Fable leads its family wherever the catalog is listed (owner's call 2026-12-01).
LEAD_PREFIXES = ("claude-fable-",)


def display_order(model_id: str) -> tuple:
    """Sort key for public model lists: the lead models first, then by id."""
    return (0 if model_id.lower().startswith(LEAD_PREFIXES) else 1, model_id)


def reserved_id(model_id: str) -> bool:
    model_id = model_id.lower()
    return model_id.startswith("reserve-") or model_id.endswith("-zaxira")


def internal_reserve(model) -> bool:
    """Reserve rows are internal even if their catalog flag is set by mistake."""
    return reserved_id(model["id"]) or (not model["listed"] and model["provider"] in ("external", "omni", "pool"))


def column(r, key: str, default: Any = "") -> Any:
    """A column that older rows or test fixtures may not have yet."""
    try:
        value = r[key]
    except (KeyError, IndexError):
        return default
    return default if value is None or value == "" else value


def _get(r, key: str) -> str:
    return column(r, key, "")


def processing_class(model) -> str:
    return "third_party" if model["provider"] in ("external", "cluster", "pool", "omni") or model["refine"] else "private"


def _cluster_caps(upstream: str) -> dict:
    """Capabilities of a cluster model (vision, file input, agent mode, image generation).

    The source is the measured `caps` of the cluster adapters, so the list is not
    kept in two places that drift apart.

    The API image does not include the cluster package. Direct DeepSeek's
    known capabilities are also available there.
    """
    if (upstream or "").lower() in ("deepseek", "deepseek-chat", "deepseek-reasoner", "deepseek-v3", "deepseek-r1"):
        return {"vision": True, "file_input": True, "files": True,
                "image_generation": False, "tool_calling": True}
    try:
        from cluster.adapters import get_adapter
    except Exception:
        return {}
    adapter = get_adapter((upstream or "").lower())
    if adapter is None:
        return {}
    c = adapter.caps
    return {
        "vision": c.vision,            # analyse attached images
        "file_input": c.files,         # pdf/txt/csv attachments
        "image_generation": c.image_gen,
        "image_editing": c.image_edit,
        "tool_calling": c.tool_calling,  # agent / subagent mode
    }


def supports_vision(model) -> bool:
    """Capability of the configured upstream, independent of the public display name."""
    provider = model["provider"]
    upstream = model["upstream_name"].lower()
    if provider == "cluster":
        return bool(_cluster_caps(upstream).get("vision"))
    name = upstream.rsplit("/", 1)[-1]
    if provider == "pool":
        return name.startswith("gemini-")
    return provider == "omni" and name.startswith(("claude-", "gpt-", "grok-", "gemini-"))


# WHEN answer verification (refine) runs — matches `app/refine.py::request_eligible`
# and `eligible`. The catalog does not promise that "every answer is verified":
# verification is conditional, and whether it actually ran is shown in each
# response's `gateway.verified` field.
VERIFICATION_POLICY = {
    "mode": "conditional",
    "applies_to": "text-only requests: no tools, no JSON mode, n=1, no image or file "
                  "attachments, and a complete, non-empty draft",
    "skipped_when": "a condition is not met or the verifier does not answer in time; "
                    "the answer is then returned unverified",
    "response_field": "gateway.verified",
}


# Same set as app/videos.VIDEO_UPSTREAMS (kept here to avoid an import cycle; a test checks they match)
VIDEO_UPSTREAMS = frozenset({"flow", "flow-pro"})
# The external source's picture and clip models (same sets as app/ext_media; a test checks).
# The picture model on a free daily allowance (app/image_free.py): an external row with a source and key of its own
FREE_IMAGE_UPSTREAM = "flux-2-klein-4b"
EXT_IMAGE_UPSTREAMS = frozenset({"wan2.7-image", "wan2.7-image-pro", "qwen-image-3.0-pro", FREE_IMAGE_UPSTREAM})
EXT_VIDEO_UPSTREAMS = frozenset({"wan3.0-video", "happyhorse-1.1-t2v", "happyhorse-1.1-i2v", "happyhorse-1.1-r2v"})
# Clip models that start from the client's picture: first frame or reference (app/ext_media.VIDEO_MEDIA)
EXT_VIDEO_IMAGE = {"happyhorse-1.1-i2v": "first_frame", "happyhorse-1.1-r2v": "reference"}
EXT_MEDIA_UPSTREAMS = EXT_IMAGE_UPSTREAMS | EXT_VIDEO_UPSTREAMS
# Those paid for by the external source's plan: they leave the catalog together when it is used up (app/media_plan.py)
PLAN_MEDIA_UPSTREAMS = EXT_MEDIA_UPSTREAMS - {FREE_IMAGE_UPSTREAM}
# Image Pro (app/gateway.py, _execute): image generation only, prompt boosted and result upscaled
IMAGE_PRO_UPSTREAM = "image-pro"


def public_model(r, hard_max: int, maintenance: frozenset = frozenset(),
                 health: dict | None = None, *, local_outage_cover: bool = False,
                 unavailable: dict | None = None) -> dict:
    """Public description. The internal name (upstream_name), provider and parameter count are NOT included.

    `maintenance` — maintenance flagged manually by an administrator (planned).
    `health` — current state from monitoring (`up`/`down`/`unknown`). The two are
    INTENTIONALLY separate: a model can be down without announced maintenance,
    and vice versa.
    `unavailable` — models switched off automatically because their latest requests all
    failed (app/model_gate.py); requests to them are refused until they work again.
    """
    third_party_provider = r["provider"] in ("external", "cluster", "pool", "omni")
    checked = bool(r["refine"])
    if r["provider"] == "cluster" and r["upstream_name"] in VIDEO_UPSTREAMS:
        # Video models (Google Flow via the cluster, app/videos.py): one clip per request, priced per clip
        extra = {"vision": False, "file_input": False, "image_generation": False, "tool_calling": False,
                 "video_generation": True}
    elif r["provider"] == "external" and r["upstream_name"] in EXT_VIDEO_UPSTREAMS:
        image_kind = EXT_VIDEO_IMAGE.get(r["upstream_name"])
        extra = {"vision": False, "file_input": False, "image_generation": False, "tool_calling": False,
                 "video_generation": True, "video_seconds": 5, "video_image_input": bool(image_kind)}
        if image_kind:
            # The picture is required here, and the studio names it by what the model does with it
            extra["video_image_required"] = True
            extra["video_image_kind"] = image_kind
    elif r["provider"] == "external" and r["upstream_name"] in EXT_IMAGE_UPSTREAMS:
        extra = {"vision": False, "file_input": False, "image_generation": True, "image_editing": False,
                 "tool_calling": False, "image_only": True, "image_resolution": "1K"}
    elif r["provider"] == "cluster" and r["upstream_name"] == IMAGE_PRO_UPSTREAM:
        extra = {"vision": False, "file_input": False, "image_generation": True, "image_editing": True,
                 "tool_calling": False, "image_only": True, "image_resolution": "2K"}
    elif r["provider"] == "cluster":
        extra = _cluster_caps(r["upstream_name"])
        if forced_variant(r["id"]):
            # Fable is a text model of the Claude family: the web chat's picture mode is not its own
            extra.update(image_generation=False, image_editing=False)
        if extra.get("image_generation"):
            extra["image_resolution"] = "1K"     # the web chat's own size (~1024 px); Image Pro is 2K
    elif r["provider"] == "local":
        # Ollama models officially support OpenAI tools (verified with opencode/aider/Qwen Code).
        # Previously this field was missing entirely and local models looked unfit for agents
        # in the catalog/docs. No vision, file input or image generation.
        extra = {"vision": False, "file_input": False, "image_generation": False, "tool_calling": True}
    elif r["provider"] in ("pool", "omni"):
        extra = {"vision": supports_vision(r), "file_input": False, "image_generation": False, "tool_calling": True}
    else:
        extra = {}
    out = {
        # The model works but is temporarily unreliable — let users know in
        # advance instead of waiting for requests to fail.
        "maintenance": r["id"] in maintenance,
        "health": "down" if r["id"] in (unavailable or {}) else (health or {}).get(r["id"], "unknown"),
        # Switched off automatically for now; it comes back on its own once it works again
        "unavailable": r["id"] in (unavailable or {}),
        "id": r["id"], "display_name": r["display_name"], "description": r["description"],
        # Brand group the catalog lists the model under; "" = ungrouped.
        "family": _get(r, "family"),
        # Per-language descriptions; the frontend falls back to the Uzbek one
        "description_ru": _get(r, "description_ru"), "description_en": _get(r, "description_en"),
        "context_window": r["context_window"], "max_output_tokens": hard_max,
        "capabilities": {
            "streaming": True,
            "reasoning": bool(r["allow_thinking"]),
            # allow_thinking=0: thinking is off, the requested level is ignored
            "reasoning_levels": [] if third_party_provider else (REASONING_LEVELS if r["allow_thinking"] else ["none"]),
            # NOT a guarantee: verification is conditional (VERIFICATION_POLICY). This
            # used to say `true` while responses often returned `verified: false`,
            # which an audit flagged as a contradiction.
            "verified_answers": False,
            "conditional_verification": checked,
            **extra,
        },
        # "third_party": request content is also sent to an external partner model while serving it
        "data_processing": processing_class(r),
        "price_in_per_1m": r["price_in_per_1m"], "price_out_per_1m": r["price_out_per_1m"],
        "enabled": bool(r["enabled"]),
    }
    if local_outage_cover and r["provider"] == "local" and out["data_processing"] == "private":
        out["outage_data_processing"] = "third_party"
    if checked:
        out["verification"] = VERIFICATION_POLICY
    return out


def health_map(db, local_state: str | None) -> dict:
    """{public model ID: up/down/unknown}, from `cluster_watch.public_status`.

    `local_state` — state of the ollama gateway (`app.state.health["state"]`).
    """
    from . import cluster_watch
    try:
        return {x["model"]: x["state"] for x in cluster_watch.public_status(db, local_state)["items"]}
    except Exception:
        return {}


def is_free(r, free_mode: bool) -> bool:
    """Free: free mode is on OR both of the model's prices are 0.

    Previously only the mode/key flag counted: model-1.0 showed `pricing.free=false`
    even with a price of 0.
    """
    return bool(free_mode) or (int(r["price_in_per_1m"] or 0) == 0 and int(r["price_out_per_1m"] or 0) == 0)


def openai_model(r, hard_max: int, free: bool = False,
                 maintenance: frozenset = frozenset(), health: dict | None = None, *,
                 local_outage_cover: bool = False, unavailable: dict | None = None) -> dict:
    m = public_model(r, hard_max, maintenance, health, local_outage_cover=local_outage_cover,
                     unavailable=unavailable)
    free = is_free(r, free)
    return {
        "id": m["id"], "object": "model", "created": r["created_at"], "owned_by": "gateway",
        "display_name": m["display_name"], "description": m["description"], "family": m["family"],
        "context_window": m["context_window"], "max_output_tokens": m["max_output_tokens"],
        "capabilities": m["capabilities"], "data_processing": m["data_processing"],
        "maintenance": m["maintenance"], "health": m["health"], "unavailable": m["unavailable"],
        **({"verification": m["verification"]} if "verification" in m else {}),
        **({"outage_data_processing": m["outage_data_processing"]} if "outage_data_processing" in m else {}),
        "pricing": {"currency": "UZS", "free": free,
                    "input_per_1m_tokens": 0 if free else m["price_in_per_1m"] / billing.MICRO,
                    "output_per_1m_tokens": 0 if free else m["price_out_per_1m"] / billing.MICRO},
    }
