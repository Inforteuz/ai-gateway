"""Image Pro size for a picture the backup drew (2026-12-08, owner's call).

Image Pro is paid as a 2K picture: the cluster draws about 1024 px and doubles it
(cluster/video_post.upscale_image: Lanczos and a light unsharp mask, high-quality JPEG). When the
cluster fails, OR's Gemini image row draws instead. A new picture is asked for at 2K there, but an
edit comes back at about 1024 px, so the gateway doubles it the same way. Pillow here, because the
API image has no ffmpeg.
"""
from __future__ import annotations

import base64
import io

MIN_SIDE = 1600          # a picture whose longer side is at least this is already Image Pro size
# The formats a drawn picture comes in (the same four image_types.py recognises). Pillow tries no
# other decoder, so TIFF, PSD, EPS, PDF and the like, where most of its advisories live, never
# parse what a provider sent (security audit 2026-12-09).
FORMATS = ("PNG", "JPEG", "WEBP", "GIF")


class UpscaleError(Exception):
    pass


def upscale_b64(b64: str) -> str | None:
    """The picture doubled as a JPEG (base64), or None when it is already big enough."""
    from PIL import Image, ImageFilter
    try:
        with Image.open(io.BytesIO(base64.b64decode(b64)), formats=FORMATS) as im:
            if max(im.size) >= MIN_SIDE:
                return None
            rgb = im.convert("RGB")
    except Exception as e:
        raise UpscaleError(f"unreadable picture: {type(e).__name__}") from None
    big = rgb.resize((rgb.width * 2, rgb.height * 2), Image.Resampling.LANCZOS)
    big = big.filter(ImageFilter.UnsharpMask(radius=2.5, percent=60, threshold=0))
    out = io.BytesIO()
    big.save(out, "JPEG", quality=92, optimize=True)
    return base64.b64encode(out.getvalue()).decode()


def to_pro_size(data: dict) -> dict:
    """Every picture of an images response at Image Pro size. UpscaleError when one cannot be:
    delivering the small picture would not be what was paid for (as on the cluster)."""
    items = data.get("data") if isinstance(data, dict) else None
    if not items:
        raise UpscaleError("no pictures in the answer")
    for item in items:
        if not isinstance(item, dict) or not item.get("b64_json"):
            raise UpscaleError("picture not returned inline")
        new = upscale_b64(item["b64_json"])
        if new:
            item["b64_json"] = new
    return data
