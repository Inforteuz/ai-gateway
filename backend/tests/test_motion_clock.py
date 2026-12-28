"""The page's own time in a motion video (2026-12-28): it ran 1000 seconds ahead, so pages that draw by
requestAnimationFrame's argument or by performance.now() came out empty, or with one blown-up scene in every frame."""
import asyncio
import pathlib
import re
import shutil
import subprocess

import pytest

from .test_motion_sound import _renderer

SRC = (pathlib.Path(__file__).resolve().parents[2] / "docker" / "motion" / "render.py").read_text()
# A white bar on a dark page of 640x360: 20 px at the start and 72 px more for each second of the page's time
PAGE = """<!doctype html><style>body{margin:0;background:#101040}#b{height:360px;width:0;background:#fff}</style><div id="b"></div>
<script>const draw = (t) => { document.getElementById("b").style.width = 20 + t * 72 + "px"; };
%s</script>"""
LOOPS = {
    "the callback's argument": "requestAnimationFrame(function f(ms) { draw(ms / 1000); requestAnimationFrame(f); });",
    "performance.now()": "requestAnimationFrame(function f() { draw(performance.now() / 1000); requestAnimationFrame(f); });",
    "time since the first frame": "let z = null; requestAnimationFrame(function f(n) { z ??= n; draw((n - z) / 1000); requestAnimationFrame(f); });",
    "the date": "const z = Date.UTC(2026, 0, 1); requestAnimationFrame(function f() { draw((Date.now() - z) / 1000); requestAnimationFrame(f); });",
}


def test_the_clock_is_given_in_seconds_and_stopped_before_the_page_exists():
    start = int(re.search(r"^CLOCK_START = (\d+)", SRC, re.M)[1])
    assert start == 1767225600                       # Playwright multiplies a bare number by 1000
    opened = SRC[SRC.index("async def _open("):SRC.index("async def record(")]
    assert opened.index("context.clock.pause_at(CLOCK_START)") < opened.index("context.new_page()")
    assert "page.clock" not in opened                # on an open page the clock is wound forward, not set


def test_a_page_is_recorded_from_its_start_however_it_tells_the_time():
    r = _renderer()
    if not shutil.which(r.FFMPEG):
        pytest.skip("ffmpeg is not installed")

    async def clips() -> dict[str, bytes]:
        async with r.async_playwright() as pw:
            try:
                browser = await r._launch(pw)
            except r.PlaywrightError:
                pytest.skip("no browser for playwright")
            out = {}
            for name, loop in LOOPS.items():
                job = r.parse({"html": PAGE % loop, "seconds": 2, "fps": 30, "width": 640, "height": 360})
                out[name], console, *_ = await r.record(browser, job, 1)
                assert not console, (name, console)
            await browser.close()
            return out

    for name, clip in asyncio.run(clips()).items():
        rows = subprocess.run([r.FFMPEG, "-v", "error", "-i", "-", "-vf", "crop=iw:2:0:0,format=gray", "-f", "rawvideo", "-"],
                              input=clip, capture_output=True, check=True, timeout=60).stdout
        times = [(sum(x > 140 for x in rows[i:i + 640]) - 20) / 72 for i in range(0, len(rows), 1280)]
        assert len(times) == 60, name
        for frame in (0, 1, 30, 59):                 # the very first frame too: it is the cover of the video
            assert abs(times[frame] - frame / 30) < 0.05, (name, frame, times[frame])
