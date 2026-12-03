"""Image data URIs carry the media type their bytes really are (2026-12-03).

A client sent WebP pictures labelled `data:image/jpeg;base64,...`. Most models ignore the label,
but one provider rejected each request with "The image was specified using the image/jpeg media
type, but the image appears to be a image/webp image" (36 failures in three minutes; the client
fell back to another model every time). The label is now taken from the first bytes.
"""
from __future__ import annotations

import base64
import binascii
import re

_DATA_URI = re.compile(r"data:(image/[A-Za-z0-9.+-]+);base64,", re.I)


def sniff(head: bytes) -> str | None:
    """Media type from the first bytes of a picture; None when it is not one we know."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def fix_data_uri(url: str) -> str:
    m = _DATA_URI.match(url) if isinstance(url, str) else None
    if not m:
        return url
    try:
        head = base64.b64decode(url[m.end():m.end() + 24] + "==", validate=False)
    except (binascii.Error, ValueError):
        return url
    real = sniff(head)
    if not real or real == m.group(1).lower():
        return url
    return f"data:{real};base64," + url[m.end():]


def fix_messages(messages):
    """The same messages with every image data URI labelled by its bytes (lists are copied
    only where something changed, so the caller's body is not modified)."""
    if not isinstance(messages, list):
        return messages
    out, changed = [], False
    for msg in messages:
        parts = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(parts, list):
            out.append(msg)
            continue
        new_parts = []
        for part in parts:
            if isinstance(part, dict) and part.get("type") in ("image_url", "input_image"):
                img = part.get("image_url")
                if isinstance(img, dict) and isinstance(img.get("url"), str):
                    fixed = fix_data_uri(img["url"])
                    if fixed is not img["url"]:
                        part = {**part, "image_url": {**img, "url": fixed}}
                elif isinstance(img, str):
                    fixed = fix_data_uri(img)
                    if fixed is not img:
                        part = {**part, "image_url": fixed}
            new_parts.append(part)
        if any(a is not b for a, b in zip(new_parts, parts)):
            changed = True
            msg = {**msg, "content": new_parts}
        out.append(msg)
    return out if changed else messages
