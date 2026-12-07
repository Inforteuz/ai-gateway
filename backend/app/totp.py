"""Time-based one-time codes (RFC 6238), the six digits an authenticator app shows.

Google Authenticator, Microsoft Authenticator, 1Password and the like all read the same
`otpauth://` link: SHA-1, 6 digits, 30-second steps. Nothing else is supported on purpose,
since several of those apps silently ignore other parameters and then show wrong codes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from urllib.parse import quote

STEP = 30
DIGITS = 6
# One step either side: a phone clock a little off, or a code typed just as it rolled over.
WINDOW = 1


def new_secret() -> str:
    """160 random bits in base32, the length RFC 4226 recommends."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _code(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def code_at(secret: str, t: float | None = None) -> str:
    return _code(secret, int((time.time() if t is None else t) // STEP))


def matching_step(secret: str, code: str, t: float | None = None) -> int | None:
    """The time step the code belongs to, or None. The caller stores the step and refuses a
    step that is not newer than the stored one, so a code seen once cannot be used again."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != DIGITS:
        return None
    now_step = int((time.time() if t is None else t) // STEP)
    for step in range(now_step - WINDOW, now_step + WINDOW + 1):
        if hmac.compare_digest(_code(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, account: str, issuer: str) -> str:
    label = quote(f"{issuer}:{account}", safe="@:")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&digits={DIGITS}&period={STEP}"


def qr_svg(text: str) -> str:
    """The link as an SVG QR code for the setup screen. Black on white with a quiet zone,
    whatever the page's theme: phone cameras read dark modules on a light ground best."""
    import segno

    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=5, border=4, dark="#000", light="#fff",
                                     xmldecl=False, svgns=True, svgclass=None, lineclass=None)
    return buf.getvalue().decode()
