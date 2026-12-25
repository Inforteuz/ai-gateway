"""Video tools the gateway runs for chat models (2026-12-17, owner's call).

In their own apps, Claude makes a motion video in Anthropic's code sandbox and ChatGPT draws with
OpenAI's hosted image tool: tools the vendor runs. Upstreams here only call functions, and the
gateway dropped those server tools, so through Smartface every model answered "I can't make
videos". When the latest user turns ask for a video or an animation, the gateway now offers the
model two functions and runs them itself (app/gateway.py, _tool_turns), as it does web_search:

- generate_video: an AI clip from the video model (Flow/Veo, `chat_video_model`), queued like
  POST /v1/videos and billed the same, one clip per call.
- render_motion_video: an animated HTML page the model writes, recorded to MP4 by the isolated
  renderer (docker/motion, `motion_base_url`). Free. Narration and music go under it while the
  speech accounts are set (`voice_keys`, app/voice.py); without them, or when they fail, it is silent.
- generate_image: only for Codex (it sends OpenAI's hosted `image_generation` tool) when the user
  asks for a picture: `chat_image_model` draws it, billed as /v1/images/generations, and the
  picture goes back as the `image_generation_call` item OpenAI's API returns (app/gateway.py).

Either result goes back to the model as a link that opens without an API key
(videos.media_link), valid for a day. Settings: `chat_media_tools` ("0" turns both off).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import time
import uuid

import httpx
from fastapi.concurrency import run_in_threadpool

from . import videos, voice
from .common import ApiError
from .db import now

log = logging.getLogger("gateway.media_tools")

VIDEO_TOOL = "generate_video"
MOTION_TOOL = "render_motion_video"
IMAGE_TOOL = "generate_image"
NAMES = frozenset({VIDEO_TOOL, MOTION_TOOL, IMAGE_TOOL})
MAX_USES = {VIDEO_TOOL: 2, MOTION_TOOL: 4, IMAGE_TOOL: 4}   # per answer; a failed render may be fixed and retried
# The line a streaming client shows while the gateway runs a slow tool: without it Claude Desktop
# showed only "Thinking" for minutes (2026-12-17). English, no emoji (the owner's choice).
PROGRESS = {VIDEO_TOOL: "Generating the video, this can take a few minutes...",
            MOTION_TOOL: "Rendering the motion video, this can take a few minutes..."}
CLIP_WAIT = 240.0         # a chat answer waits this long for its clip (SDKs time out at 600 s); then it gives the link
CLIP_POLL = 3.0
RENDER_TIMEOUT = 450.0     # the renderer's own 420 s (its queue wait included), and the reply on top
DEFAULT_VIDEO_MODEL, DEFAULT_PRO_MODEL, DEFAULT_IMAGE_MODEL = "sable-video", "sable-video-pro", "sable-image-pro"
IMAGE_SIZES = ("1024x1024", "1536x1024", "1024x1536")
VIDEO_SIZES = {"16:9": "1280x720", "9:16": "720x1280"}
MOTION_SIZES = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (1080, 1080)}
# A renderer that could not be reached is not offered again for this long. Until 2026-12-25 the model was
# told to "try again in a minute": with the renderer cut off, Codex wrote the page anew and showed the
# "Rendering" line three times in one ask, at about 50 s and 20,000 tokens each.
RENDERER_REST = 120.0
_renderer_rests_until = 0.0
MAX_HTML = 400_000
MAX_FRAMES = 900           # the renderer's own limit
VOICE_TAIL = 0.5           # seconds of picture after the last word
MAX_CLIP_BYTES = 80_000_000
DEFAULT_HOURLY_RENDERS = 30   # motion videos per account per hour (setting motion_hourly_limit)
SCAN_TURNS = 2            # the ask, and one short reply after it ("ha, qil")
SCAN_CHARS = 2000         # of the person's own words: code blocks and client notes are left out
# An ask is a verb and a medium near each other ("motion video yasab ber", "make a clip",
# "сделай ролик"), or a verb that says it alone ("animate", "нарисуй"). A bare word is not one:
# code mentions video, animation: and image all day, and an offered tool turns a streamed answer
# into one put together first (app/gateway.py _tool_turns).
_VERB = (r"(?:make|create|generate|render|produce|design|build|record|need|want|give|yasa|yarat|qil|tayyorla|"
         r"generatsiya|kerak|chiqar|сдела|созда|сгенерир|сними|смонтир|нужн|хочу|подготов)")
_NEAR = r"[^.!?\n]{0,60}?"
_VIDEO = (r"(?:video|видео|mp4|\bmotion\b|animation|animatsiya|анимаци|\bclips?\b|\bklip|ролик|клип|\breels?\b|"
          r"footage|trailer|treyler|intro\b)")
_PICTURE = (r"(?:image|picture|photo|illustration|logo|icon|banner|poster|wallpaper|rasm|surat|logotip|"
            r"изображени|картин|рисун|фото|логотип|иконк|баннер|постер)")
INTENT = re.compile(rf"{_VERB}{_NEAR}{_VIDEO}|{_VIDEO}{_NEAR}{_VERB}|\banimate\b|анимируй|\banimatsiya qil", re.I)
IMAGE_INTENT = re.compile(rf"{_VERB}{_NEAR}{_PICTURE}|{_PICTURE}{_NEAR}{_VERB}|\bdraw\b|\bchiz|нарисуй", re.I)
_NOT_WORDS = re.compile(r"```.*?(?:```|$)|<system-reminder>.*?(?:</system-reminder>|$)|<[a-z_-]+>.*?</[a-z_-]+>", re.S | re.I)


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text") or "" for p in content
                        if isinstance(p, dict) and p.get("type") in ("text", "input_text") and isinstance(p.get("text"), str))
    return ""


def asked_for(chat: dict, intent: re.Pattern = INTENT) -> bool:
    """The person's last words (the last user turn with text, and the one before it) ask for a
    video or an animation (or `intent`). Tool results and the client's own notes are not theirs."""
    seen = 0
    for m in reversed(chat.get("messages") or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        text = _NOT_WORDS.sub(" ", _text(m.get("content"))).strip()
        if not text:
            continue
        if intent.search(text[:SCAN_CHARS]):
            return True
        seen += 1
        if seen >= SCAN_TURNS:
            break
    return False


def _model_ready(db, model_id: str, video: bool = True) -> bool:
    row = db.one("SELECT provider, upstream_name FROM models WHERE id=? AND enabled=1", (model_id,))
    return row is not None and (videos.is_video_model(row) if video else not videos.is_video_model(row))


def wants_image(body: dict, chat: dict) -> bool:
    """Codex sent OpenAI's hosted image tool and the user asks for a picture."""
    tools = body.get("tools") if isinstance(body, dict) else None
    hosted = isinstance(tools, list) and any(isinstance(t, dict) and t.get("type") == "image_generation" for t in tools)
    return hosted and asked_for(chat, IMAGE_INTENT)


def _renderer_rests() -> bool:
    return time.monotonic() < _renderer_rests_until


def offer(db, chat: dict, body: dict | None = None) -> dict | None:
    """Which tools this request gets: {"video", "motion", "image": bool}, or None for none.
    Runs in a thread (database reads)."""
    video_ask, image_ask = asked_for(chat), wants_image(body or {}, chat)
    if not video_ask and not image_ask:
        return None
    s = db.get_settings()
    if s.get("chat_media_tools", "1") != "1":
        return None
    video = video_ask and _model_ready(db, s.get("chat_video_model") or DEFAULT_VIDEO_MODEL)
    motion = video_ask and bool((s.get("motion_base_url") or "").strip()) and not _renderer_rests()
    image = image_ask and _model_ready(db, s.get("chat_image_model") or DEFAULT_IMAGE_MODEL, video=False)
    if not (video or motion or image):
        return None
    return {"video": video, "motion": motion, "image": image, "sound": motion and voice.ready(s)}


# Shown only while a speech account can answer, so a model never promises sound it cannot give
_SOUND_NOTE = (
    " The page itself is recorded without sound: add sound with `music` and `voiceover`. Give the video sound unless "
    "the user wants it silent: music by default, and a voiceover when the video explains, presents or tells something. "
    "Write the voiceover in the user's language, start each line when its scene appears, and count about 12 characters "
    "a second so that it fits; a video shorter than its voiceover is made longer (30 seconds at most).")
_SOUND_PARAMS = {
    "music": {"type": "string", "description": "Background music in English: mood, genre, instruments, tempo. "
                                               "Do not name artists or songs. Leave out for none."},
    "voiceover": {"type": "array", "maxItems": voice.MAX_LINES, "description": "The narrator's lines, in order.",
                  "items": {"type": "object", "properties": {
                      "at": {"type": "number", "description": "Second of the video at which the line starts."},
                      "text": {"type": "string", "description": "The words to speak, numbers written out."}},
                      "required": ["at", "text"]}},
    "voice": {"type": "string", "enum": ["female", "male"], "description": "The narrator (default female)."},
    "voice_language": {"type": "string", "description": "Two-letter language code of the voiceover: uz, ru, en..."}}


def functions(media: dict, uses: dict) -> list[dict]:
    """The function tools offered on this turn (none once a tool's per-answer limit is reached)."""
    out = []
    if media.get("video") and uses.get(VIDEO_TOOL, 0) < MAX_USES[VIDEO_TOOL]:
        out.append({"type": "function", "function": {
            "name": VIDEO_TOOL,
            "description": (
                "Generate a short AI video clip (about 8 seconds of realistic or cinematic footage) from a text "
                "description, with the gateway's video model. It takes 2 to 7 minutes and returns a download link "
                "that works for 24 hours. Use it when the user wants a filmed-looking video: people, places, "
                "products, nature, scenes. For animated text, logos, charts or slides use render_motion_video. "
                "Each call is billed as one clip, so call it once per clip the user asked for."),
            "parameters": {"type": "object", "properties": {
                "prompt": {"type": "string", "description": "What the clip shows, in English: subject, action, "
                                                            "setting, camera movement, style, lighting."},
                "aspect_ratio": {"type": "string", "enum": list(VIDEO_SIZES), "description": "16:9 (default) or 9:16"},
                "quality": {"type": "string", "enum": ["standard", "pro"],
                            "description": "pro: richer prompt and smoother motion, costs more"}},
                "required": ["prompt"]}}})
    if media.get("motion") and uses.get(MOTION_TOOL, 0) < MAX_USES[MOTION_TOOL] and not _renderer_rests():
        out.append({"type": "function", "function": {
            "name": MOTION_TOOL,
            "description": (
                "Render a motion-graphics video (MP4) from one self-contained HTML page with CSS/JS animation: "
                "animated titles, logos, kinetic typography, charts, explainers, intros, social media posts. "
                "The page is recorded frame by frame from time 0 for `seconds`, at the chosen aspect ratio "
                "(16:9 is 1280x720, 9:16 is 720x1280, 1:1 is 1080x1080). Animate with CSS animations, the Web "
                "Animations API, requestAnimationFrame/canvas or GSAP. Libraries may load only from "
                "cdnjs.cloudflare.com, cdn.jsdelivr.net or unpkg.com, fonts from Google Fonts; nothing else is "
                "reachable. Fill exactly the viewport (no scrolling), start the animation on load, no clicks. "
                "Returns a download link that works for 24 hours, or the page's errors so you can fix and retry. Free."
                + (_SOUND_NOTE if media.get("sound") else "")),
            "parameters": {"type": "object", "properties": {
                **(_SOUND_PARAMS if media.get("sound") else {}),
                "html": {"type": "string", "description": "The complete HTML document."},
                "seconds": {"type": "number", "description": "Length, 1 to 30 (default 6)."},
                "aspect_ratio": {"type": "string", "enum": list(MOTION_SIZES), "description": "16:9 (default), 9:16 or 1:1"},
                "fps": {"type": "integer", "enum": [24, 30, 60], "description": "Frames per second (default 30)."}},
                "required": ["html"]}}})
    if media.get("image") and uses.get(IMAGE_TOOL, 0) < MAX_USES[IMAGE_TOOL]:
        out.append({"type": "function", "function": {
            "name": IMAGE_TOOL,
            "description": ("Generate a picture from a text description. The picture is shown to the user with your "
                            "answer. Each call is billed as one picture."),
            "parameters": {"type": "object", "properties": {
                "prompt": {"type": "string", "description": "What the picture shows, in detail."},
                "size": {"type": "string", "enum": list(IMAGE_SIZES), "description": "Default 1024x1024."}},
                "required": ["prompt"]}}})
    return out


def _http() -> httpx.AsyncClient:
    """The renderer's client (a function, so tests can put a fake renderer behind it)."""
    return httpx.AsyncClient(timeout=httpx.Timeout(RENDER_TIMEOUT, connect=5.0))


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_args(call: dict) -> dict:
    try:
        args = json.loads((call.get("function") or {}).get("arguments") or "{}")
    except ValueError:
        return {}
    return args if isinstance(args, dict) else {}


def _ready(link: str, what: str) -> str:
    # "Finished" and "do not make it again": a model that planned to "render and check" could not
    # watch the clip and rendered it again and again (Claude Desktop, 2026-12-17)
    return (f"The {what} is finished: {link}\nIt is an MP4 file; the link works for 24 hours and opens in a "
            f"browser without signing in. Give the user this exact link. The video cannot be checked from here; "
            f"do not make it again unless the user asks for a change.")


_RECENT: dict[tuple, tuple[str, float]] = {}
REUSE_FOR = 1800.0


def _remember_clip(digest: tuple, job_id: str) -> None:
    cutoff = time.monotonic() - REUSE_FOR
    for k in [k for k, (_, t) in _RECENT.items() if t < cutoff]:
        _RECENT.pop(k, None)
    if len(_RECENT) < 10_000:
        _RECENT[digest] = (job_id, time.monotonic())


def _recent_clip(db, key_id, digest: tuple, prompt: str) -> str | None:
    """The same key's same clip asked again within half an hour (and not failed): its job id."""
    hit = _RECENT.get(digest)
    if hit and time.monotonic() - hit[1] < REUSE_FOR:
        row = db.one("SELECT status FROM video_jobs WHERE id=?", (hit[0],))
        if row is not None and row["status"] != "failed":
            return hit[0]
    row = db.one("SELECT id FROM video_jobs WHERE key_id=? AND prompt=? AND status IN ('queued','in_progress') "
                 "ORDER BY created_at DESC LIMIT 1", (key_id, prompt))
    return row["id"] if row else None


async def _generate_video(state, key: dict, ip: str | None, args: dict) -> tuple[str, str | None]:
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return "Error: `prompt` is empty. Describe the clip and call again.", None
    settings = await run_in_threadpool(state.db.get_settings)
    pro = args.get("quality") == "pro"
    model_id = (settings.get("chat_video_pro_model") or DEFAULT_PRO_MODEL) if pro else (
        settings.get("chat_video_model") or DEFAULT_VIDEO_MODEL)
    size = VIDEO_SIZES.get(str(args.get("aspect_ratio") or "16:9"), VIDEO_SIZES["16:9"])
    # A client that timed out and sent the conversation again gets the clip already paid for
    digest = (key["id"], hashlib.sha256(f"{model_id}\0{size}\0{prompt}".encode()).hexdigest())
    job_id = await run_in_threadpool(_recent_clip, state.db, key["id"], digest, prompt)
    if job_id is None:
        job_id = "video_" + uuid.uuid4().hex[:24]
        try:
            await videos.queue(state, key, job_id=job_id, model_id=model_id, prompt=prompt, image=None,
                               seconds_given=None, size_given=size, ip=ip)
        except ApiError as e:
            return f"Error: the clip was not started: {e.body(english=True)['error']['message']}", None
        _remember_clip(digest, job_id)
        videos.wake(state)
    deadline = time.monotonic() + CLIP_WAIT
    while time.monotonic() < deadline:
        await asyncio.sleep(CLIP_POLL)
        row = await run_in_threadpool(state.db.one, "SELECT status, error, completed_at FROM video_jobs WHERE id=?", (job_id,))
        if row is None:
            break
        if row["status"] == "completed":
            return _ready(videos.media_link(job_id, row["completed_at"]), "video clip"), job_id
        if row["status"] == "failed":
            err = json.loads(row["error"]) if row["error"] else {}
            return f"Error: the clip failed: {err.get('message') or 'unknown error'}", None
    link = videos.media_link(job_id, now())
    return (f"The clip is still being made (it is queued behind other clips). It will be at this link in a few "
            f"minutes: {link}\nThe link works for 24 hours. Give the user this exact link and tell them to open it "
            f"a little later."), job_id


def _lines(args: dict) -> list[tuple[float, str]]:
    """The voiceover as (second, words); a bare string or a malformed line is read as well as it can be."""
    given = args.get("voiceover")
    given = [given] if isinstance(given, (str, dict)) else given if isinstance(given, list) else []
    out = []
    for line in given:
        at, text = (line.get("at"), line.get("text")) if isinstance(line, dict) else (0, line)
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            at = min(max(float(at or 0), 0.0), 30.0)
        except (TypeError, ValueError):
            at = 0.0
        out.append((at if at == at else 0.0, text.strip()))
    return out


async def _sound(settings: dict, args: dict, seconds: float, longest: float) -> tuple[list[dict], float, list[str]]:
    """(tracks for the renderer, the clip's length, what is missing). Raises ValueError with a message for the
    model when its voiceover cannot fit. A source that fails leaves the clip without that sound, not undone."""
    lines, tune = _lines(args), str(args.get("music") or "").strip()[:400]
    if not lines and not tune:
        return [], seconds, []
    if not voice.ready(settings):
        return [], seconds, ["sound"]
    if len(lines) > voice.MAX_LINES or sum(len(t) for _, t in lines) > voice.MAX_CHARS:
        raise ValueError(f"the voiceover is too long: at most {voice.MAX_LINES} lines and {voice.MAX_CHARS} "
                         "characters in all (about 360 characters fill 30 seconds)")
    tracks, missing = [], []
    if lines:
        language = str(args.get("voice_language") or "").strip().lower()[:2]
        try:
            spoken = await voice.narrate(settings, [t for _, t in lines], language=language if language.isalpha() else "",
                                         gender="male" if args.get("voice") == "male" else "female")
        except voice.VoiceError:
            missing.append("voiceover")
        else:
            placed, end = voice.lay_out([(at, s) for (at, _), s in zip(lines, spoken)])
            if end > longest:
                raise ValueError(f"the voiceover ends at {end:.1f} s, past the {longest:g} s the video can last. "
                                 "Shorten it or start the lines earlier")
            seconds = max(seconds, min(longest, round(end + VOICE_TAIL, 1)))
            tracks += [{"kind": "voice", "at": at, "mp3": base64.b64encode(s).decode()} for at, s in placed]
    if tune:
        try:
            tracks.append({"kind": "music", "at": 0,
                           "mp3": base64.b64encode(await voice.music(settings, tune, seconds)).decode()})
        except voice.VoiceError:
            missing.append("music")
    return tracks, seconds, missing


async def _render_motion(state, key: dict, ip: str | None, args: dict) -> tuple[str, str | None]:
    global _renderer_rests_until
    html = args.get("html")
    if not isinstance(html, str) or not html.strip():
        return "Error: `html` is empty. Write the full HTML page and call again.", None
    if len(html) > MAX_HTML:
        return f"Error: the page is longer than {MAX_HTML} characters. Make it shorter.", None
    try:
        seconds = float(args.get("seconds") or 6)
    except (TypeError, ValueError):
        seconds = 6.0
    seconds = min(max(seconds, 1.0), 30.0)
    fps = args.get("fps") if args.get("fps") in (24, 30, 60) else 30
    width, height = MOTION_SIZES.get(str(args.get("aspect_ratio") or "16:9"), MOTION_SIZES["16:9"])
    settings = await run_in_threadpool(state.db.get_settings)
    base = (settings.get("motion_base_url") or "").strip().rstrip("/")
    if not base:
        return "Error: the motion renderer is not available right now.", None
    limit = _int(settings.get("motion_hourly_limit"), DEFAULT_HOURLY_RENDERS)
    made = await run_in_threadpool(state.db.scalar, "SELECT COUNT(*) FROM video_jobs WHERE user_id=? AND model='motion' "
                                   "AND created_at > ?", (key["user_id"], now() - 3600))
    if made >= limit:
        return (f"Error: this account made {limit} motion videos in the last hour, the most allowed. "
                "Tell the user to try again later."), None
    t0 = time.monotonic()
    try:
        tracks, seconds, missing = await _sound(settings, args, seconds, max(seconds, min(30.0, MAX_FRAMES / fps)))
    except ValueError as e:
        return f"Error: {e}, and call again.", None
    try:
        async with _http() as client:
            resp = await client.post(f"{base}/render", json={"html": html, "seconds": seconds, "fps": fps, "width": width,
                                                             "height": height, **({"audio": tracks} if tracks else {})})
    except httpx.HTTPError as e:
        log.warning("motion render failed: %s", type(e).__name__)
        _renderer_rests_until = time.monotonic() + RENDERER_REST
        return ("Error: the motion renderer is not available right now, and the page is not at fault. Do not call "
                "this tool again for this request. Tell the user the video could not be rendered and to ask again "
                "in a few minutes, or make it with your own tools if you have them. Do not make a paid "
                "generate_video clip instead unless the user agrees."), None
    if resp.status_code == 200 and len(resp.content) > MAX_CLIP_BYTES:
        return "Error: the video came out too large. Use fewer seconds or a lower fps and call again.", None
    if resp.status_code != 200 or not resp.content:
        try:
            err = resp.json().get("error") or {}
        except ValueError:
            err = {}
        console = "; ".join(str(c) for c in (err.get("console") or [])[:5])
        return (f"Error: the page could not be recorded: {err.get('message') or f'status {resp.status_code}'}"
                + (f"\nPage errors: {console}" if console else "") + "\nFix the page and call again."), None
    job_id = "video_" + uuid.uuid4().hex[:24]
    done = await run_in_threadpool(
        videos.store_render, state.db, job_id=job_id, user_id=key["user_id"], key_id=key["id"], model="motion",
        source_chars=len(html), seconds=str(round(seconds)), size=f"{width}x{height}", clip=resp.content,
        owner=state.instance_id, ip=ip, latency_ms=int((time.monotonic() - t0) * 1000))
    if not done:
        return "Error: the video could not be saved.", None
    if tracks and resp.headers.get("x-audio") != "ok":
        missing = ["sound"]
    note = (f"\nThe video was made without its {' and '.join(missing)}: that is not available right now. Tell the "
            "user, and do not render it again for this.") if missing else ""
    try:
        errors = json.loads(resp.headers.get("x-console-errors") or "[]")
    except ValueError:
        errors = []
    errors = [e for e in errors if "ERR_BLOCKED_BY_CLIENT" not in str(e)]
    if errors:
        note += ("\nThe page logged errors while recording, and the video was still made. Tell the user only if "
                "they matter: " + "; ".join(str(e) for e in errors[:3]))
    return _ready(videos.media_link(job_id, done["completed_at"] or now()), "motion video") + note, job_id


# An agent client (Claude Desktop) sends a new request after each of its own tool calls, so the
# per-answer limit above did not stop a model that made the same video again and again: one ask
# was rendered five times, minutes each (2026-12-17). Per ask of the person, at most this many.
PER_ASK = {VIDEO_TOOL: 2, MOTION_TOOL: 2}
ASK_FOR = 3600.0
_MADE: dict[tuple, tuple[int, str, float]] = {}


def last_words(chat: dict) -> str:
    """The person's last own words (the last user turn with text; tool results and client notes left out)."""
    for m in reversed(chat.get("messages") or []):
        if isinstance(m, dict) and m.get("role") == "user":
            text = _NOT_WORDS.sub(" ", _text(m.get("content"))).strip()
            if text:
                return text[:SCAN_CHARS]
    return ""


async def run(state, key: dict, ip: str | None, call: dict, uses: dict, ask: str = "") -> tuple[str, str | None]:
    """Runs one gateway media call: (text for the model, link) - the link only when a clip was made."""
    name = str((call.get("function") or {}).get("name") or "")
    uses[name] = uses.get(name, 0) + 1
    if uses[name] > MAX_USES.get(name, 0):
        return f"Error: no more {name} calls are allowed in this answer.", None
    made = (name, key["id"], hashlib.sha256(ask.encode()).hexdigest()[:32]) if ask and name in PER_ASK else None
    count, last, at = _MADE.get(made, (0, "", 0.0)) if made else (0, "", 0.0)
    if time.monotonic() - at > ASK_FOR:
        count = 0
    if made and count >= PER_ASK[name]:
        return (f"Error: {count} videos were already made for this request; the latest is {last} . Do not make "
                f"another one: give the user that link and ask what they want changed."), last
    args = parse_args(call)
    text, job_id = await (_generate_video(state, key, ip, args) if name == VIDEO_TOOL
                          else _render_motion(state, key, ip, args))
    link = re.search(r"https?://\S+|/v1/media/\S+", text) if job_id else None
    if made and link:
        cutoff = time.monotonic() - ASK_FOR
        for k in [k for k, v in _MADE.items() if v[2] < cutoff]:
            _MADE.pop(k, None)
        if len(_MADE) < 10_000:
            _MADE[made] = (count + 1, link[0], time.monotonic())
    return text, link[0] if link else None


# --- what the clients send (diagnostics) ---------------------------------------------------------------------------
_SEEN: set[tuple] = set()


def note_client_tools(body: dict, protocol: str) -> None:
    """Logs, once per process for each new combination, the kinds of server tools a client sent
    (code_execution_..., image_generation...) and the names of its own tools (Claude Desktop's file
    tools decide how a clip can be shown in it). Types and names only, never the conversation."""
    tools = body.get("tools") if isinstance(body, dict) else None
    if not isinstance(tools, list):
        return
    kinds = tuple(sorted({str(t.get("type"))[:60] for t in tools
                          if isinstance(t, dict) and t.get("type") not in (None, "function", "custom", "namespace")}))
    if kinds and (protocol, kinds) not in _SEEN and len(_SEEN) < 200:
        _SEEN.add((protocol, kinds))
        log.info("client server tools (%s): %s", protocol, ", ".join(kinds))
    names = tuple(sorted({str(t.get("name") or (t.get("function") or {}).get("name") or "")[:60] for t in tools
                          if isinstance(t, dict) and t.get("type") in (None, "function", "custom")} - {""}))[:120]
    if names and (protocol, "names", names) not in _SEEN and len(_SEEN) < 200:
        _SEEN.add((protocol, "names", names))
        log.info("client tools (%s, %d): %s", protocol, len(names), ", ".join(names))
