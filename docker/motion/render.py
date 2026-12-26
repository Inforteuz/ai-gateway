"""Motion renderer: an HTML/CSS/JS animation in, an H.264 MP4 out (2026-12-17, owner's call).

Chat models make "motion videos" the way Claude does in its own sandbox: they write an animated
web page, and something records it. The gateway (app/media_tools.py) sends that page here.

Each frame is drawn at an exact time, so the clip is smooth however slow the machine is:
- JavaScript time (Date, performance.now, timers, requestAnimationFrame) runs on Playwright's
  fake clock, moved forward one frame at a time;
- CSS animations, transitions and the Web Animations API are paused and set to the frame's time;
- each frame is a screenshot, piped to ffmpeg, at 1.5 times the page's size when it is fast enough.

The page is untrusted (a model wrote it). It runs in a fresh browser context, without the
network except GET requests to a few public CDNs for libraries and fonts. This container holds
no secrets and sits on its own network with the gateway only (docker-compose.motion.yml).

POST /render {"html": str, "seconds": 1-30, "fps": 12-60, "width": int, "height": int,
              "audio": [{"kind": "voice" | "music", "at": seconds, "mp3": base64}]}   (audio optional)
  200 video/mp4 (X-Frames, X-Size, X-Console-Errors, X-Audio: ok | failed | none), or 4xx/5xx {"error": {"code", "message", "console"}}
GET /health -> {"ok": true}
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

log = logging.getLogger("motion")

MAX_HTML = 400_000
MAX_SECONDS = 30
MAX_FRAMES = 900
MAX_TRACKS = 16
MAX_AUDIO = 4_000_000            # bytes of sound in one clip; 30 s of music and 30 s of speech are about 1 MB
MAX_SIDE = 1920
MIN_SIDE = 160
# Heavy pages (blur, glass, big shadows) record at about 3 frames a second: 600 frames took 190 s
# on the server (2026-12-17), so the 900 frames allowed need more than the 240 s this was
RENDER_TIMEOUT = 420.0
LOAD_TIMEOUT = 20_000            # ms for the page and its CDN scripts to load
CONCURRENCY = int(os.getenv("MOTION_CONCURRENCY", "1"))
FFMPEG = os.getenv("MOTION_FFMPEG", "ffmpeg")
CLOCK_START = 1767225600000     # 2026-01-01T00:00:00Z
# Libraries and fonts a page may load. Everything else (other sites, private addresses, other
# methods) is refused, so a page cannot reach anything inside the network.
CDN_HOSTS = frozenset({
    "cdnjs.cloudflare.com", "cdn.jsdelivr.net", "unpkg.com", "esm.sh",
    "fonts.googleapis.com", "fonts.gstatic.com", "cdn.tailwindcss.com",
})
# The 3D kit (docker/motion/studio) and the three.js it is written for, answered from this image, not the network
STUDIO_URL = "https://studio.local/"
STUDIO = {p.name: p.read_bytes() for p in (Path(__file__).parent / "studio").glob("*.js")}
# The page is laid out at `width` x `height` and recorded with this many pixels each way per CSS pixel: 1280x720 comes
# out as 1920x1080. A page too slow for that is recorded again at its own size.
SHARP = 1.5
SHARP_BUDGET = 270.0             # seconds the frames may take at SHARP
LIGHTER = 0.72                   # a slow 3D kit page is recorded again with this many pixels each way inside, not smaller
_LOCAL_SCHEMES = ("data:", "blob:", "about:")
MAX_WAITING = int(os.getenv("MOTION_MAX_WAITING", "4"))     # renders waiting for a slot; more get 503
# Routes see HTTP only: a page's WebSocket, WebRTC and WebTransport would go around them. Sockets
# are closed (context.route_web_socket), the other two are taken away before any script runs,
# and Chromium resolves no name but the CDNs' (--host-resolver-rules).
_NO_SOCKETS = """for (const k of ["RTCPeerConnection", "webkitRTCPeerConnection", "RTCDataChannel", "RTCIceTransport",
                 "WebTransport", "RTCRtpSender", "RTCRtpReceiver"]) {
  try { Object.defineProperty(window, k, {value: undefined, writable: false, configurable: false}); } catch (e) {}
}"""
# Per frame: every CSS/WAAPI animation is paused at the frame's time, counted from when the
# renderer first saw it (an animation a script starts at 2 s begins at its own 0, not at 2 s).
_SEEK = """t => {
  const seen = window.__motionSeen || (window.__motionSeen = new WeakMap());
  for (const a of document.getAnimations()) {
    try {
      if (!seen.has(a)) seen.set(a, t);
      a.pause();
      a.currentTime = Math.max(0, t - seen.get(a));
    } catch (e) {}
  }
}"""


# 3D pages are drawn by the processor, and requestAnimationFrame fires every 16 ms of page time, 2 or 3 times in
# a frame of the clip: each time but the last is drawn for nothing (2026-12-26: 1.3 s a frame, a cartoon of
# 8 s did not fit in the time limit). The page's code still runs every time; only WebGL's drawing is left out.
_DRAW_ONCE = """for (const C of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
  if (!C) continue;
  // clear too: a page that keeps its own pace and does not draw at the last tick shows its last picture, not an empty one
  for (const k of ["drawArrays", "drawElements", "drawArraysInstanced", "drawElementsInstanced", "drawRangeElements",
                   "clear", "clearBufferfv", "clearBufferiv", "clearBufferuiv", "clearBufferfi", "blitFramebuffer"]) {
    const draw = C.prototype[k];
    if (draw) C.prototype[k] = function (...a) { if (!window.__motionSkip) return draw.apply(this, a); };
  }
}"""
TICK = 16       # ms between the fake clock's animation frames


class RenderError(Exception):
    def __init__(self, status: int, code: str, message: str, console: list[str] | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.console = status, code, message, console or []


def _even(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_SIDE <= value <= MAX_SIDE:
        raise RenderError(400, "invalid_size", f"`{name}` must be a whole number from {MIN_SIDE} to {MAX_SIDE}.")
    return value - value % 2        # H.264 with yuv420p needs even sides


def parse(body) -> dict:
    if not isinstance(body, dict):
        raise RenderError(400, "invalid_request", "The body must be a JSON object.")
    html = body.get("html")
    if not isinstance(html, str) or not html.strip():
        raise RenderError(400, "invalid_html", "`html` is required.")
    if len(html) > MAX_HTML:
        raise RenderError(400, "invalid_html", f"`html` must be at most {MAX_HTML} characters.")
    seconds = body.get("seconds", 5)
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0.5 <= seconds <= MAX_SECONDS:
        raise RenderError(400, "invalid_seconds", f"`seconds` must be from 0.5 to {MAX_SECONDS}.")
    fps = body.get("fps", 30)
    if isinstance(fps, bool) or not isinstance(fps, int) or not 12 <= fps <= 60:
        raise RenderError(400, "invalid_fps", "`fps` must be a whole number from 12 to 60.")
    frames = round(seconds * fps)
    if frames > MAX_FRAMES:
        raise RenderError(400, "too_many_frames", f"seconds x fps must be at most {MAX_FRAMES} frames.")
    return {"audio": parse_audio(body.get("audio")), "html": html, "seconds": seconds, "fps": fps, "frames": max(1, frames),
            "width": _even(body.get("width", 1280), "width"), "height": _even(body.get("height", 720), "height")}


def parse_audio(given) -> list[dict]:
    if given is None:
        return []
    if not isinstance(given, list) or len(given) > MAX_TRACKS:
        raise RenderError(400, "invalid_audio", f"`audio` must be a list of at most {MAX_TRACKS} tracks.")
    out, size = [], 0
    for t in given:
        at = t.get("at", 0) if isinstance(t, dict) else None
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 <= at <= MAX_SECONDS \
                or t.get("kind") not in ("voice", "music") or not isinstance(t.get("mp3"), str):
            raise RenderError(400, "invalid_audio", "Each track needs `kind` (voice or music), `at` and `mp3`.")
        try:
            data = base64.b64decode(t["mp3"], validate=True)
        except (binascii.Error, ValueError):
            raise RenderError(400, "invalid_audio", "`mp3` must be base64.")
        size += len(data)
        if not data or size > MAX_AUDIO:
            raise RenderError(400, "invalid_audio", f"The sound must be from 1 to {MAX_AUDIO} bytes in all.")
        out.append({"kind": t["kind"], "at": float(at), "data": data})
    return out


def audio_filter(tracks: list[dict], seconds: float) -> str:
    """The ffmpeg graph: speech at its times, music under it (quieter while there is speech in the clip)."""
    spoken = any(t["kind"] == "voice" for t in tracks)
    parts = []
    for i, t in enumerate(tracks, 1):
        chain = f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo"
        if t["kind"] == "music":
            out_at = max(0.0, seconds - 1.5)
            # One loudness whatever the track: some came out 10 dB quieter than others
            chain += (f",atrim=0:{seconds:.3f},loudnorm=I={-29 if spoken else -17}:TP=-2:LRA=7,aresample=44100,"
                      f"afade=t=in:d=0.4,"
                      f"afade=t=out:st={out_at:.3f}:d={min(1.5, seconds):.3f}")
        chain += f",adelay={round(t['at'] * 1000)}:all=1[a{i}]"
        parts.append(chain)
    names = "".join(f"[a{i}]" for i in range(1, len(tracks) + 1))
    return ";".join(parts) + f";{names}amix=inputs={len(tracks)}:normalize=0:dropout_transition=0,alimiter=limit=0.95,apad[out]"


async def add_sound(folder: str, clip: str, tracks: list[dict], seconds: float) -> str | None:
    """The clip with its sound, or None: a finished picture is not thrown away for it."""
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", clip]
    for i, t in enumerate(tracks):
        path = os.path.join(folder, f"track{i}.mp3")
        with open(path, "wb") as f:
            f.write(t["data"])
        args += ["-f", "mp3", "-i", path]
    out = os.path.join(folder, "sound.mp4")
    args += ["-filter_complex", audio_filter(tracks, seconds), "-map", "0:v", "-map", "[out]", "-c:v", "copy",
             "-c:a", "aac", "-b:a", "160k", "-t", f"{seconds:.3f}", "-movflags", "+faststart", out]
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), 60)
    except BaseException as e:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        if isinstance(e, asyncio.TimeoutError):
            log.warning("sound failed: timeout")
            return None
        raise
    if proc.returncode != 0:
        log.warning("sound failed: %s", err.decode(errors="replace")[:300])
        return None
    return out


def allowed_request(url: str, method: str) -> bool:
    if url.startswith(_LOCAL_SCHEMES):
        return True
    parts = urlsplit(url)
    return method == "GET" and parts.scheme == "https" and (parts.hostname or "").lower() in CDN_HOSTS


async def _guard(route) -> None:
    req = route.request
    if req.url.startswith(STUDIO_URL):
        body = STUDIO.get(req.url[len(STUDIO_URL):])
        await route.fulfill(status=200 if body else 404, body=body or b"", content_type="text/javascript; charset=utf-8",
                            headers={"Access-Control-Allow-Origin": "*"})
    elif allowed_request(req.url, req.method):
        await route.continue_()
    else:
        await route.abort("blockedbyclient")


async def _close_socket(ws) -> None:
    await ws.close(code=1008, reason="blocked")


def browser_args() -> list[str]:
    only_cdns = "MAP * ~NOTFOUND, " + ", ".join(f"EXCLUDE {h}" for h in sorted(CDN_HOSTS))
    return ["--disable-dev-shm-usage", "--mute-audio", "--disable-background-networking", "--disable-extensions",
            "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
            "--disable-quic", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            f"--host-resolver-rules={only_cdns}"]


class _TooSlow(Exception):
    pass


async def render(browser, job: dict) -> tuple[bytes, list[str], str, str]:
    """The clip's bytes, the page's console errors, how its sound went, and its size."""
    if max(job["width"], job["height"]) * SHARP <= MAX_SIDE:
        try:
            return await record(browser, job, SHARP)
        except _TooSlow as e:
            if e.args[0]:
                log.info("a heavy 3D scene, drawing it at %.2f", LIGHTER)
                return await record(browser, job, SHARP, LIGHTER)
            log.info("too slow for %.1fx, recording at %dx%d", SHARP, job["width"], job["height"])
    return await record(browser, job, 1)


async def record(browser, job: dict, scale: float, ratio: float = 0) -> tuple[bytes, list[str], str, str]:
    console: list[str] = []
    context = await browser.new_context(viewport={"width": job["width"], "height": job["height"]},
                                        device_scale_factor=scale, java_script_enabled=True,
                                        service_workers="block", accept_downloads=False)
    try:
        await context.route("**/*", _guard)
        await context.route_web_socket("**/*", _close_socket)
        await context.add_init_script(_NO_SOCKETS)
        await context.add_init_script(_DRAW_ONCE)
        if ratio:
            await context.add_init_script(f"window.__studioRatio = {ratio};")
        page = await context.new_page()
        page.on("console", lambda m: console.append(m.text[:300]) if m.type == "error" and len(console) < 20 else None)
        page.on("pageerror", lambda e: console.append(str(e)[:300]) if len(console) < 20 else None)
        # Fake time, the same for every render, that moves only when a frame is taken. Installed
        # clocks keep flowing with real time until paused; then a slow machine drew the animation
        # ahead of its frames (a 3 s clip showed 6 s of a canvas animation).
        await page.clock.install(time=CLOCK_START)
        await page.clock.pause_at(CLOCK_START + 1000)
        try:
            await page.set_content(job["html"], wait_until="load", timeout=LOAD_TIMEOUT)
        except PlaywrightError as e:
            raise RenderError(422, "page_load_failed", f"The page did not load: {str(e).splitlines()[0][:200]}", console)
        try:
            await page.evaluate("document.fonts ? document.fonts.ready.then(() => true) : true")
        except PlaywrightError:
            pass
        step = 1000.0 / job["fps"]
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "clip.mp4")
            ffmpeg = await asyncio.create_subprocess_exec(
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", str(job["fps"]),
                "-c:v", "mjpeg", "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-maxrate", "16M", "-bufsize", "32M",
                "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
                 "-movflags", "+faststart", "-an", out,
                stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            stdin, stderr = ffmpeg.stdin, ffmpeg.stderr
            assert stdin is not None and stderr is not None
            try:
                for i in range(job["frames"]):
                    if i == 2:
                        began = time.monotonic()        # the first two also build shaders and fonts
                    elif i == 6 and scale > 1 and not ratio and (time.monotonic() - began) / 4 * job["frames"] > SHARP_BUDGET:
                        raise _TooSlow(await page.evaluate("!!window.__studio"))
                    await page.evaluate(_SEEK, i * step)
                    # JPEG: packing a 1920x1080 PNG took 1.2 s a frame, this 0.17 s (2026-12-26)
                    shot = await page.screenshot(type="jpeg", quality=98, animations="allow", caret="hide")
                    stdin.write(shot)
                    await stdin.drain()
                    ahead = int(round((i + 1) * step) - round(i * step))
                    if ahead > TICK:
                        await page.evaluate("window.__motionSkip = true")
                        await page.clock.run_for(ahead - TICK)
                        await page.evaluate("window.__motionSkip = false")
                    await page.clock.run_for(min(ahead, TICK))
                stdin.close()
                err = await stderr.read()
                code = await ffmpeg.wait()
            except (ConnectionResetError, BrokenPipeError):
                err = await stderr.read()
                await ffmpeg.wait()
                raise RenderError(500, "encode_failed", f"ffmpeg stopped: {err.decode(errors='replace')[:200]}", console)
            except BaseException:
                if ffmpeg.returncode is None:
                    ffmpeg.kill()
                await ffmpeg.wait()
                raise
            if code != 0:
                raise RenderError(500, "encode_failed", f"ffmpeg failed: {err.decode(errors='replace')[:200]}", console)
            sound = "none"
            if job["audio"]:
                mixed = await add_sound(tmp, out, job["audio"], job["frames"] / job["fps"])
                out, sound = mixed or out, "ok" if mixed else "failed"
            with open(out, "rb") as f:
                return f.read(), console, sound, f"{round(job['width'] * scale)}x{round(job['height'] * scale)}"
    finally:
        await context.close()


async def _in_slot(app, job: dict) -> tuple[bytes, list[str], str, str]:
    async with app["slots"]:
        if not app["browser"].is_connected():       # it crashed on an earlier page
            log.warning("the browser is gone, starting it again")
            app["browser"] = await _launch(app["playwright"])
        return await render(app["browser"], job)


async def handle_render(request: web.Request) -> web.Response:
    app = request.app
    try:
        try:
            body = json.loads(await request.read())
        except ValueError:
            raise RenderError(400, "invalid_json", "The body must be JSON.")
        job = parse(body)
        t0 = time.monotonic()
        if app["waiting"] >= MAX_WAITING:
            raise RenderError(503, "busy", "The renderer is busy. Try again in a minute.")
        app["waiting"] += 1
        try:
            # The wait for a slot counts toward the time limit, so a queue cannot grow without end
            clip, console, sound, size = await asyncio.wait_for(_in_slot(app, job), RENDER_TIMEOUT)
        finally:
            app["waiting"] -= 1
        log.info("rendered %d frames %s in %.1fs", job["frames"], size, time.monotonic() - t0)
        return web.Response(body=clip, content_type="video/mp4",
                            headers={"X-Frames": str(job["frames"]), "X-Size": size,
                                     "X-Console-Errors": json.dumps(console)[:2000],
                                     "X-Audio": sound})
    except RenderError as e:
        return web.json_response({"error": {"code": e.code, "message": e.message, "console": e.console}}, status=e.status)
    except asyncio.TimeoutError:
        return web.json_response({"error": {"code": "render_timeout",
                                            "message": f"Rendering took longer than {int(RENDER_TIMEOUT)} s."}}, status=504)
    except PlaywrightError as e:
        log.warning("render failed: %s", str(e).splitlines()[0][:200])
        return web.json_response({"error": {"code": "render_failed", "message": str(e).splitlines()[0][:200]}}, status=500)


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response({"ok": request.app["browser"].is_connected()})


async def _launch(pw):
    for last in (False, False, True):
        try:
            return await pw.chromium.launch(args=browser_args())
        except PlaywrightError as e:        # once in a dozen starts it died at once (2026-12-26)
            if last:
                raise
            log.warning("the browser did not start: %s", str(e).splitlines()[0][:120])


async def _lifespan(app: web.Application):
    pw = await async_playwright().start()
    app["playwright"] = pw
    app["browser"] = await _launch(pw)
    app["slots"] = asyncio.Semaphore(CONCURRENCY)
    app["waiting"] = 0
    yield
    await app["browser"].close()
    await pw.stop()


def make_app() -> web.Application:
    app = web.Application(client_max_size=MAX_HTML * 4 + MAX_AUDIO * 4 // 3 + 8192)
    app.cleanup_ctx.append(_lifespan)
    app.router.add_post("/render", handle_render)
    app.router.add_get("/health", handle_health)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    web.run_app(make_app(), host="0.0.0.0", port=int(os.getenv("MOTION_PORT", "8090")), access_log=None,
                handler_cancellation=True)   # the gateway gave up: stop rendering
