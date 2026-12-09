"""The self-host Caddyfile that install.sh writes (security audit 2026-12-09)."""
import pathlib
import re

INSTALL = pathlib.Path(__file__).resolve().parents[2] / "install.sh"


def _caddy_site_block() -> str:
    text = INSTALL.read_text()
    (block,) = re.findall(r"\$hosts \{\n(.*?)\n\}\nEOF", text, re.S)
    return block


def test_caddy_sends_hsts():
    assert re.search(r'^\theader Strict-Transport-Security "max-age=\d{7,}"$', _caddy_site_block(), re.M)


def test_caddy_still_streams_and_limits_bodies():
    block = _caddy_site_block()
    assert "flush_interval -1" in block and "max_size 30MB" in block
