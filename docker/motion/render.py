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
              "audio": [{"kind": "voice" | "music" | "effect" | "steps" | "ambience", "at": seconds, "on": str, "mp3": base64}],
              "accept_picture": bool}   (audio optional; "steps" is one footstep, played at every landing of the
                                         3D kit's character named in "on")
  200 video/mp4 (X-Frames, X-Size, X-Console-Errors, X-Audio: ok | failed | none, X-Picture: what looks wrong),
  or 4xx/5xx {"error": {"code", "message", "console"}}; 422 bad_picture when the picture is empty, hidden or does not
  move and `accept_picture` is not set
GET /health -> {"ok": true}
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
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
MAX_TRACKS = 24
MAX_STEPS = 60                   # footsteps heard in one clip
KINDS = ("voice", "music", "effect", "steps", "ambience")
MAX_AUDIO = 4_000_000            # bytes of sound in one clip; 30 s of music and 30 s of speech are about 1 MB
MAX_SIDE = 1920
MIN_SIDE = 160
# Heavy pages (blur, glass, big shadows) record at about 3 frames a second: 600 frames took 190 s
# on the server (2026-12-17), so the 900 frames allowed need more than the 240 s this was
RENDER_TIMEOUT = 420.0
LOAD_TIMEOUT = 20_000            # ms for the page and its CDN scripts to load
CONCURRENCY = int(os.getenv("MOTION_CONCURRENCY", "1"))
FFMPEG = os.getenv("MOTION_FFMPEG", "ffmpeg")
CLOCK_START = 1767225600        # 2026-01-01T00:00:00Z, in seconds: Playwright's clock reads a bare number as seconds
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
LATER_TIMEOUT = 1700.0           # a render nobody waits for (`later`), its place in the queue not counted
LATER_BUDGET = 1000.0            # and what its frames may take at SHARP
KEEP = 900.0                     # seconds a finished one is kept for the gateway to fetch
MAX_LOOKS = 9                    # small pictures taken of a 3D page before it is recorded
VOICE_BYTES = 16_000             # a second of the gateway's speech (mp3 at 128 kbit/s)
_ID = re.compile(r"[a-z0-9_]{8,64}")
CALM_SHELL = Path(__file__).parent / "calm-shell"    # made in the Dockerfile: the browser under `nice`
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
    later = body.get("later")
    if later is not None and (not isinstance(later, str) or not _ID.fullmatch(later)):
        raise RenderError(400, "invalid_later", "`later` must be the job's id.")
    return {"later": later, "audio": parse_audio(body.get("audio")), "accept_picture": body.get("accept_picture") is True, "html": html, "seconds": seconds, "fps": fps, "frames": max(1, frames),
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
                or t.get("kind") not in KINDS or not isinstance(t.get("mp3"), str):
            raise RenderError(400, "invalid_audio", "Each track needs `kind`, `at` and `mp3`.")
        try:
            data = base64.b64decode(t["mp3"], validate=True)
        except (binascii.Error, ValueError):
            raise RenderError(400, "invalid_audio", "`mp3` must be base64.")
        size += len(data)
        if not data or size > MAX_AUDIO:
            raise RenderError(400, "invalid_audio", f"The sound must be from 1 to {MAX_AUDIO} bytes in all.")
        out.append({"kind": t["kind"], "at": float(at), "on": str(t.get("on") or "")[:60], "by": str(t.get("by") or "")[:60],
                    "pitch": min(max(float(t["pitch"]), 0.7), 1.5) if isinstance(t.get("pitch"), (int, float)) else 1.0, "data": data})
    return out


def landings(steps, on: str) -> list[tuple[float, float]]:
    """(second, loudness) of a character's footsteps; two feet that land together are heard once."""
    known = []
    for s in steps if isinstance(steps, list) else []:
        try:
            known.append((float(s["t"]), float(s.get("power", 1)), str(s.get("name", ""))))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    own = [k for k in known if k[2] == on] or known       # a name that is not in the page: everybody
    out: list[tuple[float, float]] = []
    for t, power, _ in sorted(own):
        if t >= 0 and (not out or t - out[-1][0] > 0.09):
            out.append((t, min(max(power, 0.1), 1.0)))
    return out[:MAX_STEPS]


# Loudest sample (dB) of an effect and of a footstep; average level of the place's own sound; and how much lower under speech
EFFECT_PEAK, STEP_PEAK, AMBIENCE_MEAN, UNDER_SPEECH = -8.0, -11.0, -31.0, 4.0
_VARY = (1.0, 0.94, 1.05, 0.98, 1.03, 0.92, 1.01, 0.96)      # each step a little different, or it sounds like a machine


def audio_filter(tracks: list[dict], seconds: float, steps=None) -> str:
    """The ffmpeg graph: speech at its times, music under it (quieter while there is speech in the clip), effects at
    theirs, a footstep at every landing, the place's own sound throughout. `level` is {"max", "mean"} in dB."""
    spoken = any(t["kind"] == "voice" for t in tracks)
    lower = UNDER_SPEECH if spoken else 0.0
    parts, names = [], []
    for i, t in enumerate(tracks, 1):
        chain, level = f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo", t.get("level") or {}
        if t["kind"] == "voice" and abs(t.get("pitch", 1.0) - 1) > 0.01:       # a child: higher, and as long as before
            chain += f",asetrate={round(44100 * t['pitch'])},aresample=44100,atempo={1 / t['pitch']:.4f}"
        if t["kind"] == "music":
            out_at = max(0.0, seconds - 1.5)
            # One loudness whatever the track: some came out 10 dB quieter than others
            chain += (f",atrim=0:{seconds:.3f},loudnorm=I={-29 if spoken else -17}:TP=-2:LRA=7,aresample=44100,"
                      f"afade=t=in:d=0.4,"
                      f"afade=t=out:st={out_at:.3f}:d={min(1.5, seconds):.3f}")
        elif t["kind"] == "ambience":
            gain = min(30.0, AMBIENCE_MEAN - lower - level.get("mean", AMBIENCE_MEAN))
            chain += (f",atrim=0:{seconds:.3f},volume={gain:.1f}dB,afade=t=in:d=0.3,"
                      f"afade=t=out:st={max(0.0, seconds - 0.8):.3f}:d={min(0.8, seconds):.3f}")
        elif t["kind"] in ("effect", "steps"):
            step = t["kind"] == "steps"
            gain = min(30.0, (STEP_PEAK if step else EFFECT_PEAK) - lower - level.get("max", -8.0))
            chain += f",silenceremove=start_periods=1:start_threshold=-42dB,volume={gain:.1f}dB"
            if step:
                at = [x for x in landings(steps, t["on"]) if x[0] < seconds - 0.05]
                if not at:
                    parts.append(chain + ",anullsink")
                    continue
                chain += ",atrim=0:0.55,afade=t=out:st=0.33:d=0.22"
                parts.append(chain + f",asplit={len(at)}" + "".join(f"[s{i}_{k}]" for k in range(len(at))))
                for k, (when, power) in enumerate(at):
                    vary = _VARY[k % len(_VARY)]
                    parts.append(f"[s{i}_{k}]asetrate={round(44100 * vary)},aresample=44100,volume={power * (0.75 + 0.25 * vary):.2f},"
                                 f"adelay={round(when * 1000)}:all=1[a{i}_{k}]")
                    names.append(f"[a{i}_{k}]")
                continue
        chain += f",adelay={round(t['at'] * 1000)}:all=1[a{i}]"
        parts.append(chain)
        names.append(f"[a{i}]")
    if not names:
        return ";".join(parts + [f"anullsrc=r=44100:cl=stereo,atrim=0:{seconds:.3f}[out]"])
    return ";".join(parts) + (f";{''.join(names)}amix=inputs={len(names)}:normalize=0:dropout_transition=0,"
                              "alimiter=limit=0.95,apad[out]")


async def _ffmpeg(args: list[str], timeout: float, data: bytes | None = None) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        FFMPEG, "-hide_banner", *args, stdin=asyncio.subprocess.DEVNULL if data is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out, err


async def level_of(path: str) -> dict:
    """The loudest sample and the average level of a sound, in dB ({} when unknown)."""
    try:
        _, _, err = await _ffmpeg(["-nostats", "-i", path, "-af", "volumedetect", "-f", "null", "-"], 20)
    except asyncio.TimeoutError:
        return {}
    found = dict(re.findall(r"(max|mean)_volume: (-?[\d.]+) dB", err.decode(errors="replace")))
    return {k: float(v) for k, v in found.items()}


def envelope(pcm: bytes, each: int = 320) -> list[float]:
    """How open a mouth is while these words are heard: loudness 0..1, 25 values a second (8 kHz, 16 bit, mono)."""
    words = memoryview(pcm[:len(pcm) - len(pcm) % 2]).cast("h")
    loud = [(sum(v * v for v in words[i:i + each]) / each) ** 0.5 for i in range(0, len(words) - each + 1, each)]
    top = sorted(loud)[int(len(loud) * 0.92)] if loud else 0
    return [round(min(1.0, max(0.0, v / top - 0.08)), 2) for v in loud] if top > 60 else []


async def speech(tracks: list[dict]) -> list[dict]:
    """The spoken lines as the page sees them (window.__studioVoice): when each is heard, whose it is, how loud."""
    async def line(t: dict) -> dict:
        try:
            _, pcm, _ = await _ffmpeg(["-loglevel", "error", "-f", "mp3", "-i", "-", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], 20, t["data"])
        except asyncio.TimeoutError:
            pcm = b""
        return {"at": t["at"], "end": round(t["at"] + (len(pcm) / 16_000 or len(t["data"]) / VOICE_BYTES), 2), "by": t.get("by") or "", "level": envelope(pcm)}
    return list(await asyncio.gather(*(line(t) for t in tracks if t["kind"] == "voice")))


async def add_sound(folder: str, clip: str, tracks: list[dict], seconds: float, steps=None) -> str | None:
    """The clip with its sound, or None: a finished picture is not thrown away for it."""
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", clip]
    for i, t in enumerate(tracks):
        path = os.path.join(folder, f"track{i}.mp3")
        with open(path, "wb") as f:
            f.write(t["data"])
        if t["kind"] in ("effect", "steps", "ambience"):
            t["level"] = await level_of(path)
        args += [*(["-stream_loop", "-1"] if t["kind"] == "ambience" else []), "-f", "mp3", "-i", path]
    out = os.path.join(folder, "sound.mp4")
    args += ["-filter_complex", audio_filter(tracks, seconds, steps), "-map", "0:v", "-map", "[out]", "-c:v", "copy",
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


# --- does the picture show anything? (2026-12-26: a 10 s clip was white fog, and the model called it finished)
LOOK_W, LOOK_H = 96, 54


def _spread(values: list[int]) -> int:
    values = sorted(values)
    return values[int(len(values) * 0.97)] - values[int(len(values) * 0.03)]


def judge(pictures: list[bytes], kit: bool, whole: bool = True) -> str:
    """What is wrong with these small RGB pictures of a clip, in words for the page's author, or "".
    `kit`: a scene of the 3D kit, which always has a hero. `whole`: they span the clip, so something must move."""
    if not pictures:
        return ""
    empty = hidden = 0
    for p in pictures:
        light = [(p[k] * 2 + p[k + 1] * 5 + p[k + 2]) >> 3 for k in range(0, len(p) - 2, 3)]
        if _spread(light) <= 3 and max(light) - min(light) <= 24:
            empty += 1
        # the middle of the picture, where the hero is: titles and the sky are left out
        middle = [y * LOOK_W + x for y in range(LOOK_H // 4, LOOK_H * 19 // 20) for x in range(LOOK_W // 8, LOOK_W * 7 // 8)]
        tint = [p[k * 3] - p[k * 3 + 2] for k in middle]
        if _spread([light[k] for k in middle]) + _spread(tint) < HIDDEN:
            hidden += 1
    if empty > len(pictures) * 0.7:
        return "the picture is one flat colour nearly all the time: nothing is drawn, or it is outside the frame"
    if kit and hidden > len(pictures) * 0.5:
        return ("the scene cannot be seen: fog, exposure or an object right in front of the camera hides the hero. Remove "
                "`light` and `exposure` from studio(), and check that the camera is not inside anything")
    if whole and len(pictures) > 3 and all(
            sum(abs(a - b) for a, b in zip(x, pictures[0])) / len(x) < 0.012 for x in pictures[1:]):
        return "nothing moves in the whole video: start the animation on load and make it depend on time"
    return ""


ENCODE = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-maxrate", "16M", "-bufsize", "32M",
          "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", "-movflags", "+faststart"]
HIDDEN = 40
_SMALL = f"scale={LOOK_W}:{LOOK_H}:flags=area,format=rgb24"


def _cut(raw: bytes) -> list[bytes]:
    size = LOOK_W * LOOK_H * 3
    return [raw[i:i + size] for i in range(0, len(raw) - size + 1, size)]


WALK_W, WALK_H = 32, 18


def walk(frames: list[bytes], fps: float, kit: bool) -> tuple[list[tuple[int, int]], str]:
    """Every frame of a clip as a small grey picture: the flashes (first and last frame of each, one or two frames unlike
    those around them, which are alike) and what else is wrong, in words. A cut is no flash: after it nothing comes back."""
    def apart(a: bytes, b: bytes) -> float:
        return sum(abs(x - y) for x, y in zip(a, b)) / len(a)

    flashes, i = [], 1
    while i < len(frames) - 1:
        if apart(frames[i], frames[i - 1]) > FLASH:
            for n in (1, 2):
                if i + n < len(frames) and apart(frames[i + n], frames[i - 1]) < FLASH / 4 and apart(frames[i + n - 1], frames[i + n]) > FLASH:
                    flashes.append((i, i + n - 1))
                    i += n
                    break
        i += 1
    blank = still = longest = held = 0
    where = 0
    for k, f in enumerate(frames):
        blank = blank + 1 if _spread(list(f)) <= 3 else 0
        if blank > longest and k + 1 < len(frames) - fps * 0.5 and k - blank >= fps * 0.5:      # a fade in or out is no fault
            longest, where = blank, k + 1 - blank
        still = still + 1 if k and f == frames[k - 1] else 0
        held = max(held, still)
    if longest > fps * 0.7:
        return flashes, f"the picture is empty for {longest / fps:.1f} s from {where / fps:.1f} s on"
    if kit and held > fps * 2:
        return flashes, f"the picture stands still for {held / fps:.1f} s"
    return flashes, ""


FLASH = 24.0                     # mean difference of two grey pictures, of 255


async def look_at(clip: str, seconds: float, kit: bool, fps: float) -> str:
    """judge() on eight pictures of a finished clip and walk() on all of them. Never fails the clip by itself; a flash of
    a frame or two is mended in it."""
    async def small(vf: str) -> bytes:
        return (await _ffmpeg(["-loglevel", "error", "-i", clip, "-vf", vf, "-f", "rawvideo", "-"], 60))[1]

    try:
        raw, grey = await asyncio.gather(small(f"fps={8 / seconds:.4f},{_SMALL}"),
                                         small(f"scale={WALK_W}:{WALK_H}:flags=area,format=gray"))
    except asyncio.TimeoutError:
        return ""
    size = WALK_W * WALK_H
    frames = [grey[i:i + size] for i in range(0, len(grey) - size + 1, size)]
    flashes, wrong = await asyncio.to_thread(walk, frames, fps, kit)
    if 0 < len(flashes) <= MAX_FLASHES:
        await _mend(clip, flashes)
    if flashes:
        log.warning("%d flashes in %d frames: %s", len(flashes), len(frames), flashes[:MAX_FLASHES])
    return judge(_cut(raw), kit) or wrong


MAX_FLASHES = 6                  # more than that is meant: a storm, a strobe


async def _mend(clip: str, flashes: list[tuple[int, int]]) -> None:
    """Each flash is replaced by the frame before it. The clip stays as it was when that does not work."""
    chain, last = "", "0:v"
    for n, (a, b) in enumerate(flashes):
        chain += f"[{last}]split[a{n}][b{n}];[a{n}][b{n}]freezeframes=first={a}:last={b}:replace={a - 1}[v{n}];"
        last = f"v{n}"
    out = clip + ".mended.mp4"
    try:
        code, _, err = await _ffmpeg(["-loglevel", "error", "-y", "-i", clip, "-filter_complex", chain.rstrip(";"), "-map", f"[{last}]",
                                      *ENCODE, "-an", out], 120)
    except asyncio.TimeoutError:
        return
    if code == 0 and os.path.getsize(out) > 0:
        os.replace(out, clip)
    else:
        log.warning("a flash could not be mended: %s", (err or b"")[:200])


def lost(seen: list[tuple[float, list]]) -> str:
    """A character of the kit that is outside the picture, or a speck in it, in most of the moments looked at."""
    names = dict.fromkeys(str(c.get("name")) for _, all_ in seen for c in all_ if isinstance(c, dict))
    for name in names:
        asked = sum(1 for _, all_ in seen for c in all_ if c.get("name") == name)      # a shot of somebody else does not count
        out = [t for t, all_ in seen for c in all_ if c.get("name") == name and not c.get("seen")]
        small = [t for t, all_ in seen for c in all_ if c.get("name") == name and c.get("seen") and (c.get("tall") or 0) < 0.05]
        if len(out) * 2 > asked:
            return (f"the character \"{name}\" is outside the picture at {', '.join(f'{t:.1f}' for t in out)} s: name that character in `on` of the shot, use s.follow(), or "
                    "keep the path inside what the camera sees")
        if len(small) * 2 > asked:
            return f"the character \"{name}\" is too small to see: bring the camera closer"
    return ""


LOOK_TIMEOUT = 150.0
AUDIT_TIMEOUT = 60.0
MAX_FAULTS = 4                   # told at once: the page's author mends them together, not one a try


def physics(found: dict | None) -> str:
    """What studio/audit.js measured on every frame, the worst first, in words for the page's author."""
    texts = [str(f.get("text"))[:260] for f in (found or {}).get("faults") or [] if isinstance(f, dict) and f.get("text")]
    if not texts:
        return ""
    more = f"; and {len(texts) - MAX_FAULTS} more like these" if len(texts) > MAX_FAULTS else ""
    return "the scene is not physically right: " + "; ".join(texts[:MAX_FAULTS]) + more


async def look_ahead(browser, job: dict) -> str:
    """Quick, small pictures of a 3D page and the physics of all its frames, before the minutes it takes to record: a broken
    scene goes back at once. With `accept_picture` (the author has no more tries) what is wrong is returned instead."""
    console: list[str] = []
    context = await _open(browser, job, 1, 0.45, console)
    try:
        page = context.pages[0]
        now, pictures, seen = 0.0, [], []
        started = await page.evaluate("window.__studioStarted !== false")
        moments = await page.evaluate("window.__studioShots || []") or [job["seconds"] * k for k in (0.12, 0.5, 0.88)]
        moments = sorted({round(float(t), 2) for t in moments if 0 <= float(t) < job["seconds"]})
        for t in moments[::max(1, -(-len(moments) // MAX_LOOKS))]:
            t *= 1000
            await page.evaluate("window.__motionSkip = true")
            await page.clock.run_for(max(TICK, round(t - now) - TICK))
            await page.evaluate("window.__motionSkip = false")
            await page.clock.run_for(TICK)
            now = t
            await page.evaluate(_SEEK, t)
            pictures.append(await page.screenshot(type="jpeg", quality=80, animations="allow", caret="hide"))
            seen.append((t / 1000, await page.evaluate("window.__studioCheck ? window.__studioCheck() : []")))
        # Then every frame of the clip is played without being drawn, and bodies are measured (studio/audit.js)
        began = time.monotonic()
        try:
            found = await asyncio.wait_for(page.evaluate(
                "([s, f]) => { window.__motionSkip = true; return window.__studioAudit ? window.__studioAudit(s, f) : null }",
                [job["seconds"], min(job["fps"], 30)]), AUDIT_TIMEOUT)
        except (PlaywrightError, asyncio.TimeoutError) as e:      # the check must never cost a good clip
            log.warning("the physics check did not finish: %s", (str(e).splitlines() or [type(e).__name__])[0][:200])
            found = None
        if found:
            log.info("physics of %d frames in %.1fs: %d faults", found["frames"], time.monotonic() - began, len(found["faults"]))
    finally:
        await context.close()
    code, raw, _ = await _ffmpeg(["-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-i", "-", "-vf", _SMALL, "-f", "rawvideo", "-"],
                                 20, b"".join(pictures))
    broken = [c for c in console if "ERR_BLOCKED" not in c]
    wrong = (judge(_cut(raw), True, whole=False) if code == 0 else "") or lost(seen)
    wrong = wrong or physics(found)
    if not started:
        wrong = f"the page stopped before s.start(): {broken[0] if broken else 'nothing was drawn'}"
    if wrong and not job["accept_picture"]:
        raise RenderError(422, "bad_picture", f"{wrong[0].upper()}{wrong[1:]}.", console)
    return wrong


async def _looked(browser, job: dict) -> str:
    """look_ahead() for a story. When its picture is taken as it is, a check that does not finish stops nothing."""
    if STUDIO_URL not in job["html"]:
        return ""
    try:
        return await asyncio.wait_for(look_ahead(browser, job), LOOK_TIMEOUT) or ""
    except (PlaywrightError, RenderError, asyncio.TimeoutError):
        if not job["accept_picture"]:
            raise
        return ""


async def render(browser, job: dict) -> tuple[bytes, list[str], str, str, str]:
    """The clip's bytes, the page's console errors, how its sound went, its size, and what looks wrong in it."""
    known = "" if job["later"] else await _looked(browser, job)
    clip = await _draw(browser, job)
    return *clip[:4], clip[4] or known


async def _draw(browser, job: dict) -> tuple[bytes, list[str], str, str, str]:
    if max(job["width"], job["height"]) * SHARP <= MAX_SIDE:
        try:
            return await record(browser, job, SHARP)
        except _TooSlow as e:
            if e.args[0]:
                log.info("a heavy 3D scene, drawing it at %.2f", LIGHTER)
                return await record(browser, job, SHARP, LIGHTER)
            log.info("too slow for %.1fx, recording at %dx%d", SHARP, job["width"], job["height"])
    return await record(browser, job, 1)


async def _open(browser, job: dict, scale: float, ratio: float, console: list[str]):
    """The page, loaded and stopped at its first moment, in a context of its own (the caller closes it)."""
    context = await browser.new_context(viewport={"width": job["width"], "height": job["height"]},
                                        device_scale_factor=scale, java_script_enabled=True,
                                        service_workers="block", accept_downloads=False)
    try:
        await context.route("**/*", _guard)
        await context.route_web_socket("**/*", _close_socket)
        await context.add_init_script(_NO_SOCKETS)
        await context.add_init_script(_DRAW_ONCE)
        if job.get("speech"):
            await context.add_init_script(f"window.__studioVoice = {json.dumps(job['speech'])};")
        await context.add_init_script(f"window.__studioSeconds = {job['seconds']:.3f};")
        if ratio:
            await context.add_init_script(f"window.__studioRatio = {ratio};")
        # Fake time, the same for every render, that moves only when a frame is taken. It is stopped before the page
        # exists, so the page's scripts start at performance.now() == 0. On an open page pause_at winds the clock
        # forward instead: a page that draws by requestAnimationFrame's own argument, and half of them do, was
        # recorded from its 1000th second, empty or with its last scene blown up (2026-12-28).
        await context.clock.pause_at(CLOCK_START)
        page = await context.new_page()
        page.on("console", lambda m: console.append(m.text[:300]) if m.type == "error" and len(console) < 20 else None)
        page.on("pageerror", lambda e: console.append(str(e)[:300]) if len(console) < 20 else None)
        try:
            await page.set_content(job["html"], wait_until="load", timeout=LOAD_TIMEOUT)
        except PlaywrightError as e:
            raise RenderError(422, "page_load_failed", f"The page did not load: {str(e).splitlines()[0][:200]}", console)
        try:
            await page.evaluate("document.fonts ? document.fonts.ready.then(() => true) : true")
        except PlaywrightError:
            pass
    except BaseException:
        await context.close()
        raise
    return context


async def record(browser, job: dict, scale: float, ratio: float = 0) -> tuple[bytes, list[str], str, str, str]:
    console: list[str] = []
    context = await _open(browser, job, scale, ratio, console)
    try:
        page = context.pages[0]
        step = 1000.0 / job["fps"]
        await page.clock.run_for(TICK)          # a page that draws only in requestAnimationFrame is blank until its first tick
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "clip.mp4")
            ffmpeg = await asyncio.create_subprocess_exec(
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", str(job["fps"]),
                "-c:v", "mjpeg", "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
                *ENCODE, "-an", out,
                stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            stdin, stderr = ffmpeg.stdin, ffmpeg.stderr
            assert stdin is not None and stderr is not None
            try:
                for i in range(job["frames"]):
                    if i == 2:
                        began = time.monotonic()        # the first two also build shaders and fonts
                    elif i == 6 and scale > 1 and not ratio and (time.monotonic() - began) / 4 * job["frames"] > (LATER_BUDGET if job["later"] else SHARP_BUDGET):
                        raise _TooSlow(await page.evaluate("!!window.__studio"))
                    job["done"] = i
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
            wrong = await look_at(out, job["frames"] / job["fps"], STUDIO_URL in job["html"], job["fps"])
            if wrong and not job["accept_picture"] and not job["later"]:
                raise RenderError(422, "bad_picture", f"{wrong[0].upper()}{wrong[1:]}.", console)
            sound = "none"
            if job["audio"]:
                steps = await page.evaluate("window.__studioSteps || []")
                mixed = await add_sound(tmp, out, job["audio"], job["frames"] / job["fps"], steps)
                out, sound = mixed or out, "ok" if mixed else "failed"
            with open(out, "rb") as f:
                return f.read(), console, sound, f"{round(job['width'] * scale)}x{round(job['height'] * scale)}", wrong
    finally:
        await context.close()


async def _browser(app, which: str = "browser"):
    """`browser` for the videos somebody waits for, `calm` for the stories: that one gives way to the first."""
    if app[which] is None or not app[which].is_connected():         # not started yet, or it crashed on an earlier page
        if app[which] is not None:
            log.warning("the browser is gone, starting it again")
        app[which] = await _launch(app["playwright"], calm=which == "calm")
    return app[which]


async def _later(app, job: dict) -> None:
    """Records a clip nobody waits for. What becomes of it is asked with GET /render/{id}."""
    try:
        async with app["slow"]:                 # beside the quick ones: a title card does not wait ten minutes for a story
            t0 = time.monotonic()
            job["state"] = "drawing"
            job["result"] = await asyncio.wait_for(render(await _browser(app, "calm"), job), LATER_TIMEOUT)
            log.info("rendered %d frames %s later in %.1fs", job["frames"], job["result"][3], time.monotonic() - t0)
    except RenderError as e:
        job["error"] = {"code": e.code, "message": e.message, "console": e.console}
    except asyncio.TimeoutError:
        job["error"] = {"code": "render_timeout", "message": f"Rendering took longer than {int(LATER_TIMEOUT)} s."}
    except Exception as e:                      # the gateway is told, whatever it was
        log.warning("render failed: %s", (str(e).splitlines() or [type(e).__name__])[0][:200])
        job["error"] = {"code": "render_failed", "message": (str(e).splitlines() or [type(e).__name__])[0][:200]}
    job["state"], job["ended"], job["html"], job["audio"] = "ended", time.monotonic(), "", []


def _clip(job: dict, clip: bytes, console: list[str], sound: str, size: str, wrong: str) -> web.Response:
    return web.Response(body=clip, content_type="video/mp4",
                        headers={"X-Frames": str(job["frames"]), "X-Size": size, "X-Console-Errors": json.dumps(console)[:2000],
                                 "X-Audio": sound, "X-Picture": json.dumps(wrong[:900])})


async def handle_later(request: web.Request) -> web.Response:
    jobs = request.app["later"]
    for k in [k for k, j in jobs.items() if j.get("ended") and time.monotonic() - j["ended"] > KEEP]:
        jobs.pop(k)
    job = jobs.get(request.match_info["id"])
    if job is None:
        return web.json_response({"error": {"code": "not_found", "message": "No such render."}}, status=404)
    if job["state"] != "ended":
        return web.json_response({"state": job["state"], "done": job.get("done", 0), "frames": job["frames"]}, status=202)
    if job.get("error"):
        return web.json_response({"error": job["error"]}, status=422)
    return _clip(job, *job["result"])


async def _in_slot(app, job: dict) -> tuple[bytes, list[str], str, str, str]:
    async with app["slots"]:
        return await render(await _browser(app), job)


async def handle_render(request: web.Request) -> web.Response:
    app = request.app
    try:
        try:
            body = json.loads(await request.read())
        except ValueError:
            raise RenderError(400, "invalid_json", "The body must be JSON.")
        job = parse(body)
        t0 = time.monotonic()
        job["speech"] = await speech(job["audio"])
        if job["later"]:
            queued = [j for j in app["later"].values() if not j.get("ended")]
            if job["later"] in app["later"]:
                return web.json_response({"id": job["later"]}, status=202)
            if len(queued) >= MAX_WAITING:
                raise RenderError(503, "busy", "The renderer is busy. Try again in a few minutes.")
            wrong = ""
            if STUDIO_URL in job["html"]:
                async with app["looks"]:
                    wrong = await _looked(await _browser(app), job)
            app["later"][job["later"]] = job
            job["state"], job["task"] = "waiting", asyncio.create_task(_later(app, job))
            ahead = sum(j["frames"] - j.get("done", 0) for j in app["later"].values() if j is not job and not j.get("ended"))   # counted now: another may have joined during the look
            log.info("a later render of %d frames, %d frames before it, looked at in %.1fs", job["frames"], ahead, time.monotonic() - t0)
            return web.json_response({"id": job["later"], "ahead": ahead, **({"wrong": wrong[:900]} if wrong else {})}, status=202)
        if app["waiting"] >= MAX_WAITING:
            raise RenderError(503, "busy", "The renderer is busy. Try again in a minute.")
        app["waiting"] += 1
        try:
            # The wait for a slot counts toward the time limit, so a queue cannot grow without end
            clip, console, sound, size, wrong = await asyncio.wait_for(_in_slot(app, job), RENDER_TIMEOUT)
        finally:
            app["waiting"] -= 1
        log.info("rendered %d frames %s in %.1fs", job["frames"], size, time.monotonic() - t0)
        return _clip(job, clip, console, sound, size, wrong)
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


async def _launch(pw, calm: bool = False):
    """`calm`: with a low priority. A title card made beside a story took 240 s and not 39 (2026-12-28): both drew with every core."""
    shell = str(CALM_SHELL) if calm and CALM_SHELL.exists() else None
    for last in (False, False, True):
        try:
            return await pw.chromium.launch(args=browser_args(), **({"executable_path": shell} if shell else {}))
        except PlaywrightError as e:        # once in a dozen starts it died at once (2026-12-26)
            if last:
                raise
            log.warning("the browser did not start: %s", str(e).splitlines()[0][:120])


async def _lifespan(app: web.Application):
    pw = await async_playwright().start()
    app["playwright"] = pw
    app["browser"], app["calm"] = await _launch(pw), None       # the second one starts with the first story
    app["slots"] = asyncio.Semaphore(CONCURRENCY)
    app["slow"], app["looks"], app["later"] = asyncio.Semaphore(CONCURRENCY), asyncio.Semaphore(1), {}
    app["waiting"] = 0
    yield
    for job in app["later"].values():
        job["task"].cancel()
    for browser in filter(None, (app["browser"], app["calm"])):
        await browser.close()
    await pw.stop()


def make_app() -> web.Application:
    app = web.Application(client_max_size=MAX_HTML * 4 + MAX_AUDIO * 4 // 3 + 8192)
    app.cleanup_ctx.append(_lifespan)
    app.router.add_post("/render", handle_render)
    app.router.add_get("/render/{id}", handle_later)
    app.router.add_get("/health", handle_health)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    web.run_app(make_app(), host="0.0.0.0", port=int(os.getenv("MOTION_PORT", "8090")), access_log=None,
                handler_cancellation=True)   # the gateway gave up: stop rendering
