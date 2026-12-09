"""Image and file links in a request must point to the public internet.

The providers behind the gateway can download a linked image or file themselves, and some of
them run inside our own network: OmniRoute on the host, the pool. A link such as
"http://169.254.169.254/latest/meta-data/" (cloud metadata), "http://127.0.0.1:8080/" or a LAN
address would then be read from inside that network on the client's behalf (security audit
2026-12-09). The cluster path already pins public addresses (cluster/attachments.py); this
check covers every other provider before the request leaves the gateway.

Every address the link's host resolves to must be public. Inline data: URLs are not links and
pass untouched. A host that does not resolve is refused too: a name only the provider's
network knows is exactly what this must not forward.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

from .common import ApiError

# Part types that may carry a link, and the keys a link can sit under in them
# (OpenAI image_url / input_image / file, Anthropic image and document sources).
_PARTS = ("image_url", "input_image", "file", "input_file", "document", "image")
_KEYS = ("image_url", "file_url", "url", "file", "source")
_INNER = ("url", "file_url", "file_data", "image_url")
_MAX_LINKS = 32
_RESOLVE_SECONDS = 3.0

REFUSED_UZ = "Rasm yoki fayl havolasi ochiq internetdagi manzilga olib borishi kerak."
REFUSED_EN = "An image or file link must point to a public internet address."


def _is_link(value) -> bool:
    return isinstance(value, str) and value.strip().lower().startswith(("http://", "https://", "//"))


def attachment_links(body: dict) -> list[str]:
    """The http(s) links among a chat request's image and file parts, in order, without repeats."""
    links: list[str] = []
    for message in body.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") not in _PARTS:
                continue
            for key in _KEYS:
                value = part.get(key)
                if isinstance(value, dict):
                    value = next((value[k] for k in _INNER if _is_link(value.get(k))), None)
                if _is_link(value):
                    links.append(str(value).strip())
    return list(dict.fromkeys(links))


def is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # is_global leaves out private, loopback, link-local (169.254.169.254), CGNAT, reserved and
    # documentation ranges
    return ip.is_global and not ip.is_multicast


async def _addresses(host: str) -> list:
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(loop.getaddrinfo(host, None, type=socket.SOCK_STREAM), _RESOLVE_SECONDS)
    except (OSError, asyncio.TimeoutError, UnicodeError):
        return []
    found = []
    for info in infos:
        try:
            found.append(ipaddress.ip_address(str(info[4][0]).split("%")[0]))
        except ValueError:
            continue
    return found


async def link_is_public(url: str) -> bool:
    try:
        parts = urlsplit("https:" + url if url.startswith("//") else url)
        host = parts.hostname
    except ValueError:
        return False
    if not host:
        return False
    addresses = await _addresses(host)
    return bool(addresses) and all(is_public_ip(ip) for ip in addresses)


async def check_links(body: dict) -> None:
    """Raises 400 when an image or file link points anywhere but the public internet."""
    links = attachment_links(body)
    if not links:
        return
    if len(links) > _MAX_LINKS:
        raise ApiError(400, "too_many_links", f"Bitta so'rovda {_MAX_LINKS} tadan ortiq havola bo'lmasin.",
                       en=f"A request may carry at most {_MAX_LINKS} image or file links.")
    results = await asyncio.gather(*(link_is_public(url) for url in links))
    if not all(results):
        raise ApiError(400, "invalid_image_url", REFUSED_UZ, en=REFUSED_EN)
