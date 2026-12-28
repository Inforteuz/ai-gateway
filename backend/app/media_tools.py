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
- motion_3d_guide: the instructions of the renderer's 3D kit (app/motion_guide.py), read before a 3D page is written.
- run_video_code: a Python program the model writes, run in the isolated code sandbox (docker/sandbox),
  which returns the MP4 it made. Free. Offered to the owner only unless `chat_code_sandbox` says otherwise.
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
import os
import random
import re
import time
import uuid

import httpx
from fastapi.concurrency import run_in_threadpool

from . import motion_guide, videos, voice
from .common import ApiError
from .db import now

log = logging.getLogger("gateway.media_tools")

VIDEO_TOOL = "generate_video"
MOTION_TOOL = "render_motion_video"
CODE_TOOL = "run_video_code"
GUIDE_TOOL = "motion_3d_guide"     # the 3D kit's instructions, read only when a 3D video is made
IMAGE_TOOL = "generate_image"
NAMES = frozenset({VIDEO_TOOL, MOTION_TOOL, CODE_TOOL, GUIDE_TOOL, IMAGE_TOOL})
MAX_USES = {GUIDE_TOOL: 1, VIDEO_TOOL: 2, MOTION_TOOL: 4, CODE_TOOL: 4, IMAGE_TOOL: 4}   # per answer; a failed render may be fixed and retried
# The line a streaming client shows while the gateway runs a slow tool: without it Claude Desktop
# showed only "Thinking" for minutes (2026-12-17). No emoji (the owner's choice). The model writes it itself
# (`status`), in the language of the chat and about this very video; until 2026-12-26 it was one English
# sentence every time. These are said when it leaves the line out.
SLOW = frozenset({VIDEO_TOOL, MOTION_TOOL, CODE_TOOL})
MAX_STATUS = 200
PROGRESS = {
    "uz": ("Videoni tayyorlayapman, bir necha daqiqa vaqt oladi...", "Ish boshlandi, video bir necha daqiqada tayyor bo'ladi...",
           "Video ustida ishlayapman, biroz kutib turing...", "Sahnalarni yig'yapman, bu bir necha daqiqa davom etadi..."),
    "uz-cyrl": ("Видеони тайёрлаяпман, бир неча дақиқа вақт олади...", "Иш бошланди, видео бир неча дақиқада тайёр бўлади...",
                "Видео устида ишлаяпман, бироз кутиб туринг..."),
    "ru": ("Готовлю видео, это займёт несколько минут...", "Работа началась, видео будет готово через несколько минут...",
           "Собираю сцены, нужно немного подождать...", "Делаю ролик, обычно это занимает пару минут..."),
    "en": ("Making your video, this takes a few minutes...", "Work has started, the video will be ready in a few minutes...",
           "Putting the scenes together, hang on a little...", "Your video is on its way, give it a couple of minutes..."),
}
_STATUS_PARAM = {"type": "string", "description": (
    "One short sentence shown to the user while they wait: what you are making and that it takes a few minutes. Write it "
    "in the language the user writes in, about this video in particular, in fresh words each time. No emoji, no links, "
    "no tool or model names.")}
_UZ_CYRILLIC = re.compile(r"[ўқғҳ]", re.I)
_CYRILLIC = re.compile(r"[а-яё]", re.I)
_UZ_LATIN = re.compile(r"[og][‘’ʻʼ'`]|\b(?:menga|qil|yasa|yarat|tayyorla|ber|kerak|bilan|haqida|uchun|bo.lsin|birorta|salom)\w*", re.I)
CLIP_WAIT = 240.0         # a chat answer waits this long for its clip (SDKs time out at 600 s); then it gives the link
CLIP_POLL = 3.0
SANDBOX_SOCKET = os.getenv("SF_SANDBOX_SOCKET", "/run/sandbox/run.sock")
CODE_SECONDS = 280         # a program's own time limit
CODE_START_WAIT = 25.0     # the sandbox starts anew after each program
CODE_QUEUE_WAIT = 90.0     # for other people's programs to end; past it the model is told to do it another way
MAX_RUNS_AN_HOUR = 20      # programs one account may start, the failed ones too: motion_hourly_limit counts only videos
MAX_CODE = 200_000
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
MAX_3D_SECONDS = 24.0      # a page with the 3D kit
# A story in 3D takes 5 to 15 minutes to draw, longer than a chat answer may last: the renderer looks at the page at
# once (a broken one goes back to the model), draws it in the background, and the answer carries the link (2026-12-28).
FRAME_SECONDS = 1.9        # a frame of the kit, for telling how long it takes
COLLECT_EVERY, COLLECT_FOR = 4.0, 3300.0
LOST_AFTER = 180.0         # the renderer does not answer for this long: the video is not coming
_PLAIN_3D = re.compile(r"three(?:\.module|\.core)?(?:\.min)?\.js|npm/three@|/three@|\bfrom\s*['\"]three['\"]|new\s+THREE\.")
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
    code = _code_for(s) if video_ask and os.path.exists(SANDBOX_SOCKET) else ""
    if not (video or motion or image or code):
        return None
    return {"video": video, "motion": motion, "image": image, "sound": motion and voice.ready(s), "code": code}


def _code_for(settings: dict) -> str:
    """Whose requests may run code: "owner" (admin accounts), "all", or "" for nobody."""
    who = str(settings.get("chat_code_sandbox") or "").strip()
    return who if who in ("owner", "all") else ""


def for_account(db, media: dict | None, key: dict) -> dict | None:
    """The same tools without the code sandbox for an account it is not open to. Runs in a thread."""
    if media and media.get("code") == "owner" and not videos._owners(db, key["user_id"]):
        return {**media, "code": ""}
    return media


def status_line(args: dict, ask: str) -> str:
    """The sentence the person sees while a slow tool runs: the model's own, else one of ours in their language."""
    said = args.get("status")
    said = " ".join(said.split()) if isinstance(said, str) else ""
    if said and len(said) <= MAX_STATUS and "://" not in said:
        return said
    language = ("uz-cyrl" if _UZ_CYRILLIC.search(ask) else "ru" if _CYRILLIC.search(ask)
                else "uz" if _UZ_LATIN.search(ask) else "en")
    return random.choice(PROGRESS[language])


# Shown only while a speech account can answer, so a model never promises sound it cannot give
_SOUND_NOTE = (
    " The page itself is recorded without sound: add sound with `music` and `voiceover`. Give the video sound unless "
    "the user wants it silent: music by default, and a voiceover when the video explains, presents or tells something. "
    "Write the voiceover in the user's language, start each line when its scene appears, and count about 12 characters "
    "a second so that it fits; a video shorter than its voiceover is made longer (30 seconds at most, 24 in 3D). When the "
    "user gives a script or a story, or describes events, always have a narrator tell it, let the characters say their "
    "own lines (`by`), and show every event in the order given. Add `effects` "
    "for what the viewer sees happen: footsteps, landings, a door, a whoosh with a title, wind or birds behind it all. "
    "Two to five fitting sounds; with them keep the music soft or leave it out.")
_SOUND_PARAMS = {
    "music": {"type": "string", "description": "Background music in English: mood, genre, instruments, tempo. "
                                               "Do not name artists or songs. Leave out for none."},
    "voiceover": {"type": "array", "maxItems": voice.MAX_LINES, "description": "Everything that is spoken, in order: the narrator's lines, and the characters' own.",
                  "items": {"type": "object", "properties": {
                      "text": {"type": "string", "description": "The words to speak, numbers written out."},
                      "at": {"type": "number", "description": "Second of the video at which the line starts. Left out: right "
                                                              "after the line before it."},
                      "by": {"type": "string", "description": "The character who says it: the `name` given to s.actor() in the 3D "
                                                              "kit, whose lips then move. Leave out for the narrator."},
                      "voice": {"type": "string", "enum": list(voice.KINDS), "description": "The character's voice."}},
                      "required": ["text"]}},
    "effects": {"type": "array", "maxItems": voice.MAX_EFFECTS, "description": "Sound effects.",
                "items": {"type": "object", "properties": {
                    "text": {"type": "string", "description": "The sound in English: what makes it, the material, the place. "
                                                              "For footsteps describe ONE step."},
                    "at": {"type": "number", "description": "Second at which it happens (a sound heard once)."},
                    "seconds": {"type": "number", "description": "Its length, 0.5 to 8 (default 1.5)."},
                    "on": {"type": "string", "description": "Footsteps: the `name` of a character of the "
                                                            "3D kit. The sound is played at each of its landings by itself."},
                    "ambience": {"type": "boolean", "description": "true: the sound of the place, quiet, through the whole video."}},
                    "required": ["text"]}},
    "voice": {"type": "string", "enum": ["female", "male"], "description": "The narrator: a gender (default female), and a voice that suits "
                                                                       "is found, another one in each video."},
    "voice_style": {"type": "string", "enum": list(voice.STYLES), "description": "What the narrator does: tells a story, teaches, "
                                                                                "advertises, or talks to a friend."},
    "voice_language": {"type": "string", "description": "Two-letter language code of the voiceover: uz, ru, en..."}}


def _sound_params(media: dict) -> dict:
    """The sound part of the tool, with the voices there are; without the choice when the request already made it."""
    params, voices = dict(_SOUND_PARAMS), media.get("voices") or []
    if media.get("voice"):
        params.pop("voice")
        params.pop("voice_style")
    elif voices:
        # A voice of another language is named only by its id: any of them speaks every language, with an accent
        native = [f"{v['id']} ({', '.join(x for x in (v['age'], v['tone'], v['use']) if x)})" for v in voices if v["native"]]
        others = [f"{v['id']} ({v['tone'] or v['use']})" for v in voices if not v["native"]]
        params["voice"] = {"type": "string", "description": (
            "The narrator: `female` or `male` (default female), and a voice that suits is found, another one in each video. "
            "Give an id only when the user wants a certain voice, or when you change a video that was made with it. "
            + ("Native speakers: " + "; ".join(native) + ". " if native else "")
            + ("Speak any language: " + "; ".join(others) + "." if others else ""))}
        line = dict(params["voiceover"])
        item = {**line["items"], "properties": {**line["items"]["properties"], "voice": {
            "type": "string", "description": f"The character's voice: {', '.join(voice.KINDS)}, or an id from `voice`."}}}
        params["voiceover"] = {**line, "items": item}
    return params


async def with_voices(settings: dict, media: dict) -> dict:
    """The tools of one answer: the voices to choose from, and the cast its video keeps when it is made again.
    Raises LookupError when the voice the request asks for is not there."""
    media = {**media, "cast": {}}
    if not media.get("sound"):
        return media
    voices, asked = await voice.catalog(settings), str(media.get("voice") or "").strip().lower()
    media.update(voices=voices, voice=asked)
    if asked and voices and asked not in ("female", "male") and asked not in {v["id"] for v in voices}:
        raise LookupError(asked)
    return media


def _voice_note(cast: dict, asked: str) -> str:
    """What the model tells the user about the voice, so that they can keep it or change it."""
    used = cast.get("")
    if not used:
        return ""
    lost = f" The voice they asked for ({asked}) could not speak now; say so." if voice.is_id(asked) and asked != used else ""
    return (f"\nThe narrator's voice is {used}. Give the user this id in a few words, so that they can ask for the same voice or "
            f"another; when you change this video later, pass it as `voice`.{lost}")


def functions(media: dict, uses: dict) -> list[dict]:
    """The function tools offered on this turn (none once a tool's per-answer limit is reached)."""
    out = []
    if media.get("video") and uses.get(VIDEO_TOOL, 0) < MAX_USES[VIDEO_TOOL]:
        out.append({"type": "function", "function": {
            "name": VIDEO_TOOL,
            "description": (
                "Generate a short AI video clip (about 8 seconds, with sound) from a text description, with the gateway's "
                "video model. It takes 1 to 7 minutes and returns a download link that works for 24 hours. This is the "
                "tool for anything that should look real or like a film: people, animals, places, products, nature, and "
                "3D animated cartoons with characters, also when the user calls that a motion video. For animated text, "
                "logos, charts or slides use render_motion_video. If a description is refused, rewrite it once with "
                "clearly original characters and another style; if that fails too, offer or make a 3D scene with "
                "render_motion_video. Each call is billed as one clip, so call it once per clip the user asked for."),
            "parameters": {"type": "object", "properties": {
                "status": _STATUS_PARAM,
                "prompt": {"type": "string", "description": (
                    "The shot, in English, 60 to 150 words, as a director describes it: the subject and exactly how it looks "
                    "(age, clothes, materials, fur, colours); one clear action that fits 8 seconds; the place; time of day "
                    "and light (where it comes from, haze, reflections); the camera (shot size, lens, one slow movement, "
                    "depth of field); the sound. Realistic: add \"photorealistic, natural skin and fabric texture, real "
                    "physics, full-frame cinema camera, 35mm lens, sharp focus\". 3D cartoon: add \"high-end 3D animated "
                    "feature film, detailed fur and materials, soft global illumination, sharp detail\". Only original "
                    "characters: never name films, studios, brands or real people. One scene without cuts, no text in "
                    "the picture.")},
                "aspect_ratio": {"type": "string", "enum": list(VIDEO_SIZES), "description": "16:9 (default) or 9:16"},
                "quality": {"type": "string", "enum": ["standard", "pro"],
                            "description": "pro: richer prompt and smoother motion, costs more"}},
                "required": ["status", "prompt"]}}})
    if media.get("motion") and uses.get(MOTION_TOOL, 0) < MAX_USES[MOTION_TOOL] and not _renderer_rests():
        out.append({"type": "function", "function": {
            "name": MOTION_TOOL,
            "description": (
                "Render a motion-graphics video (MP4) from one self-contained HTML page with CSS/JS animation: "
                "animated titles, logos, kinetic typography, charts, explainers, intros, social media posts, and "
                "3D stories: a script or described events acted out by ready 3D characters (people, children, robots, animals) "
                "that walk, talk with moving lips, hug and show feelings, with a narrator and film cuts. "
                "The page is recorded frame by frame from time 0 for `seconds`, at the chosen aspect ratio "
                "(lay it out for 1280x720 at 16:9, 720x1280 at 9:16, 1080x1080 at 1:1; it is recorded sharper than that). Animate with CSS animations, the Web "
                "Animations API, requestAnimationFrame/canvas or GSAP. Libraries may load only from "
                "cdnjs.cloudflare.com, cdn.jsdelivr.net or unpkg.com, fonts from Google Fonts; nothing else is "
                "reachable. For anything in 3D call motion_3d_guide first and use the 3D kit it describes: plain three.js "
                "looks cheap. Fill exactly the viewport (no scrolling), start the animation on load, no clicks. "
                "Returns a download link that works for 24 hours, or the page's errors so you can fix and retry. Free."
                + (_SOUND_NOTE if media.get("sound") else "")),
            "parameters": {"type": "object", "properties": {
                "status": _STATUS_PARAM,
                **(_sound_params(media) if media.get("sound") else {}),
                "html": {"type": "string", "description": "The complete HTML document."},
                "seconds": {"type": "number", "description": "Length, 1 to 30, in 3D 1 to 24 (default 6)."},
                "aspect_ratio": {"type": "string", "enum": list(MOTION_SIZES), "description": "16:9 (default), 9:16 or 1:1"},
                "fps": {"type": "integer", "enum": [24, 30, 60], "description": "Frames per second (default 30)."}},
                "required": ["status", "html"]}}})
        if uses.get(GUIDE_TOOL, 0) < MAX_USES[GUIDE_TOOL]:
            out.append({"type": "function", "function": {
                "name": GUIDE_TOOL,
                "description": ("How to make a good-looking 3D video with render_motion_video: the built-in 3D kit (film light, "
                                "materials, fur, trees, grass, camera) with an example. Read it before writing any 3D page. "
                                "Instant and free."),
                "parameters": {"type": "object", "properties": {}}}})
    if media.get("code") and uses.get(CODE_TOOL, 0) < MAX_USES[CODE_TOOL]:
        out.append({"type": "function", "function": {
            "name": CODE_TOOL,
            "description": (
                "Run a Python 3.12 program in an isolated sandbox and get the MP4 it makes. Use it when code suits the video "
                "better than a web page: mathematics and geometry (manim), simulations, data in motion (matplotlib), frames "
                "drawn one by one (Pillow, numpy, OpenCV), editing and sound put together with moviepy or ffmpeg. For "
                "animated text, design and three.js 3D prefer render_motion_video when it is offered. Installed: manim "
                "(no LaTeX: use Text, not Tex or MathTex), numpy, scipy, matplotlib, Pillow, opencv, moviepy 2, pydub, "
                "ffmpeg; Noto, DejaVu and Liberation fonts. There is no network and no input files. Write the result to "
                f"output.mp4 in the current folder (H.264, yuv420p, at most 1280x720 and 60 seconds). The program has "
                f"{CODE_SECONDS} seconds. For manim call it with subprocess, for example `manim -qm --format mp4 scene.py "
                "Name`; the newest MP4 is taken when there is no output.mp4. Returns a download link that works for 24 "
                "hours, or the program's output so you can fix and retry. Free."),
            "parameters": {"type": "object", "properties": {
                "status": _STATUS_PARAM,
                "code": {"type": "string", "description": "The complete Python program."}},
                "required": ["status", "code"]}}})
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


def _lines(args: dict) -> list[dict]:
    """The voiceover as {"at" (None: after the line before), "text", "by" ("" the narrator), "voice"}; a bare string or a
    malformed line is read as well as it can be."""
    def known(kind) -> bool:
        return isinstance(kind, str) and (kind in voice.KINDS or voice.is_id(kind))
    narrator = args.get("voice") if known(args.get("voice")) else "female"
    kinds: dict[str, str] = {}
    given = args.get("voiceover")
    given = [given] if isinstance(given, (str, dict)) else given if isinstance(given, list) else []
    out = []
    for line in given:
        line = line if isinstance(line, dict) else {"text": line}
        at, text, by = line.get("at"), line.get("text"), str(line.get("by") or "").strip()[:60]
        by = "" if by.lower() in ("narrator", "diktor", "диктор") else by
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            at = None if at is None else min(max(float(at), 0.0), 30.0)
        except (TypeError, ValueError):
            at = None
        kind = line.get("voice") if known(line.get("voice")) else kinds.get(by)
        kinds[by] = narrator if not by else kind or "male"      # one voice for a character from the first line to the last
        out.append({"at": at if at == at else None, "text": text.strip(), "by": by, "voice": kinds[by]})
    return out


def _effects(args: dict, seconds: float) -> list[dict]:
    """The sound effects asked for, as {"kind", "at", "on", "text", "seconds"}; malformed ones are left out."""
    out = []
    for e in args.get("effects") if isinstance(args.get("effects"), list) else []:
        text = " ".join(str(e.get("text") or "").split())[:300] if isinstance(e, dict) else ""
        if not text:
            continue
        on = str(e.get("on") or "").strip()[:60]
        kind = "steps" if on else "ambience" if e.get("ambience") is True else "effect"
        at, long = (float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None
                    for v in (e.get("at"), e.get("seconds")))
        at = max(at or 0.0, 0.0) if kind == "effect" else 0.0
        if at < seconds:
            out.append({"kind": kind, "at": round(at, 2), "on": on, "text": text, "seconds": long})
    return out[:voice.MAX_EFFECTS]


async def _make_effects(settings: dict, wanted: list[dict]) -> list[dict]:
    """The tracks of the effects that could be made."""
    gate = asyncio.Semaphore(voice.AT_ONCE)

    async def make(e: dict) -> dict | None:
        async with gate:
            try:
                sound = await voice.effect(settings, e["kind"], e["text"], e["seconds"])
            except voice.VoiceError:
                return None
        return {"kind": e["kind"], "at": e["at"], "on": e["on"], "mp3": base64.b64encode(sound).decode()}
    return [t for t in await asyncio.gather(*(make(e) for e in wanted)) if t]


async def _sound(settings: dict, args: dict, seconds: float, longest: float) -> tuple[list[dict], float, list[str]]:
    """(tracks for the renderer, the clip's length, what is missing). Raises ValueError with a message for the
    model when its voiceover cannot fit. A source that fails leaves the clip without that sound, not undone."""
    lines, tune = _lines(args), str(args.get("music") or "").strip()[:400]
    effects = _effects(args, seconds)
    if not lines and not tune and not effects:
        return [], seconds, []
    if not voice.ready(settings):
        return [], seconds, ["sound"]
    if len(lines) > voice.MAX_LINES or sum(len(x["text"]) for x in lines) > voice.MAX_CHARS:
        raise ValueError(f"the voiceover is too long: at most {voice.MAX_LINES} lines and {voice.MAX_CHARS} "
                         "characters in all (about 360 characters fill 30 seconds)")
    tracks, missing = [], []
    if lines:
        language = str(args.get("voice_language") or "").strip().lower()[:2]
        try:
            spoken = await voice.narrate(settings, [x["text"] for x in lines], language=language if language.isalpha() else "",
                                         speakers=[(x["by"], x["voice"]) for x in lines],
                                         style=str(args.get("voice_style") or ""), account=args.get("account"), known=args.get("cast"))
        except voice.VoiceError:
            missing.append("voiceover")
        else:
            placed, end = voice.lay_out([(x["at"], s) for x, s in zip(lines, spoken)])
            whose = {id(s): x for x, s in zip(lines, spoken)}
            if end > longest:
                raise ValueError(f"the voiceover ends at {end:.1f} s, past the {longest:g} s the video can last. "
                                 "Shorten it or start the lines earlier")
            seconds = max(seconds, min(longest, round(end + VOICE_TAIL, 1)))
            tracks += [{"kind": "voice", "at": at, "by": whose[id(s)]["by"], "pitch": voice.pitch(whose[id(s)]["voice"]),
                        "mp3": base64.b64encode(s).decode()} for at, s in placed]
    if tune:
        try:
            tracks.append({"kind": "music", "at": 0,
                           "mp3": base64.b64encode(await voice.music(settings, tune, seconds)).decode()})
        except voice.VoiceError:
            missing.append("music")
    if effects:
        made = await _make_effects(settings, effects)
        tracks += made
        if len(made) < len(effects):
            missing.append("sound effects (some of them)" if made else "sound effects")
    return tracks, seconds, missing


_HOURLY_LIMIT = ("Error: this account made {} motion videos in the last hour, the most allowed. "
                 "Tell the user to try again later.")


def _made_this_hour(db, user_id: int) -> int:
    return db.scalar("SELECT COUNT(*) FROM video_jobs WHERE user_id=? AND model='motion' AND created_at > ?",
                     (user_id, now() - 3600))


def _without(missing: list[str]) -> str:
    return (f"\nThe video was made without its {' and '.join(missing)}: that is not available right now. Tell the "
            "user, and do not render it again for this.") if missing else ""


_TASKS: set[asyncio.Task] = set()


def _keep(work) -> None:
    task = asyncio.create_task(work)
    _TASKS.add(task)                        # a task nobody holds may be collected half way
    task.add_done_callback(_TASKS.discard)


async def _collect(state, base: str, job_id: str, started: int) -> None:
    """Fetches a clip the renderer draws in the background and ends its job, whatever happens."""
    error, heard, shown = {"code": "generation_failed", "message": "The video could not be made."}, time.monotonic(), -1
    while now() - started < COLLECT_FOR and time.monotonic() - heard < LOST_AFTER:
        try:
            async with _http() as client:
                resp = await client.get(f"{base}/render/{job_id}")
        except httpx.HTTPError:
            await asyncio.sleep(COLLECT_EVERY)
            continue
        heard = time.monotonic()
        if resp.status_code == 200 and 0 < len(resp.content) <= MAX_CLIP_BYTES:
            if resp.headers.get("x-picture", '""') != '""':
                log.warning("motion video sent with a bad picture: %s", resp.headers["x-picture"][:80])
            await run_in_threadpool(videos.finish_job, state.db, job_id, status_code=200, clip=resp.content,
                                    size=resp.headers.get("x-size", "")[:12] or None, latency_ms=(now() - started) * 1000)
            return
        if resp.status_code != 202:
            try:
                error["message"] = str((resp.json().get("error") or {}).get("message") or error["message"])[:300]
            except (ValueError, AttributeError):
                pass
            break
        done = resp.json()
        percent = min(99, int(100 * done.get("done", 0) / max(1, done.get("frames", 1))))
        if percent >= shown + 5:
            shown = percent
            await run_in_threadpool(videos.set_progress, state.db, job_id, percent)
        await asyncio.sleep(COLLECT_EVERY)
    log.warning("motion video %s failed: %s", job_id, error["message"][:120])
    await run_in_threadpool(videos.finish_job, state.db, job_id, status_code=502, error=error, label="motion_failed")


async def caretaker(app) -> None:
    """After a restart: the videos the renderer still draws for the process that is gone are fetched by this one."""
    while True:
        try:
            settings = await run_in_threadpool(app.state.db.get_settings)
            base = (settings.get("motion_base_url") or "").strip().rstrip("/")
            for job in (await run_in_threadpool(videos.adopt_renders, app.state.db, app.state.instance_id)) if base else []:
                log.info("motion video %s taken over", job["id"])
                _keep(_collect(app.state, base, job["id"], job["created_at"]))
        except Exception as e:
            log.warning("motion caretaker: %s", type(e).__name__)
        await asyncio.sleep(videos.RECOVER_EVERY)


async def _wait_or_link(state, job_id: str, resp: httpx.Response, frames: float, missing: list[str]) -> str:
    """A short clip is waited for; a longer one is answered with its link at once, and appears there."""
    try:
        told = resp.json()
        ahead, wrong = float(told.get("ahead") or 0), str(told.get("wrong") or "")
    except (ValueError, TypeError, AttributeError):
        ahead, wrong = 0.0, ""
    if wrong:
        log.warning("motion video drawn with a known fault: %s", wrong[:80])
    needs = (frames + ahead) * FRAME_SECONDS
    deadline = time.monotonic() + (CLIP_WAIT if needs < CLIP_WAIT else 0)
    while time.monotonic() < deadline:
        await asyncio.sleep(CLIP_POLL)
        row = await run_in_threadpool(state.db.one, "SELECT status, error, completed_at FROM video_jobs WHERE id=?", (job_id,))
        if row is None or row["status"] == "failed":
            return f"Error: the video failed: {json.loads(row['error'])['message'] if row and row['error'] else 'unknown error'}"
        if row["status"] == "completed":
            return _ready(videos.media_link(job_id, row["completed_at"]), "motion video") + _without(missing) + _known(wrong)
    minutes = max(2, round(max(needs - (CLIP_WAIT if needs < CLIP_WAIT else 0), 60) / 60 * 1.15) + 1)
    return (f"The page was checked{'' if wrong else ' and is good'}; the video is being drawn now and will be at this link in about {minutes} "
            f"minutes: {videos.media_link(job_id, now())}\nThe link can be opened at once: the page shows the video by itself "
            "when it is ready, and works for 24 hours. Give the user this exact link and the time, and say in one or two "
            "sentences what the video shows. Do not say it is finished, and do not make it again." + _without(missing) + _known(wrong))


def _known(wrong: str) -> str:
    """What the check found in a page that is drawn all the same, because the model has no more tries."""
    return (f"\nThe picture does not look right: {wrong}. No more tries are left in this answer. Tell the user this honestly "
            "and offer to make the video again; do not call it finished or good.") if wrong else ""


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
    longest = 30.0
    story = motion_guide.STUDIO in html
    if story:                               # drawn by the processor, 1 to 2 s a frame
        fps, longest = 24, MAX_3D_SECONDS
        seconds = min(seconds, longest)
    elif _PLAIN_3D.search(html):
        return ("Error: this page draws 3D with plain three.js, which comes out flat and cheap. Write it again with the 3D "
                f"kit:\n\n{motion_guide.GUIDE}"), None
    width, height = MOTION_SIZES.get(str(args.get("aspect_ratio") or "16:9"), MOTION_SIZES["16:9"])
    settings = await run_in_threadpool(state.db.get_settings)
    base = (settings.get("motion_base_url") or "").strip().rstrip("/")
    if not base:
        return "Error: the motion renderer is not available right now.", None
    limit = _int(settings.get("motion_hourly_limit"), DEFAULT_HOURLY_RENDERS)
    if await run_in_threadpool(_made_this_hour, state.db, key["user_id"]) >= limit:
        return _HOURLY_LIMIT.format(limit), None
    t0 = time.monotonic()
    try:
        tracks, seconds, missing = await _sound(settings, args, seconds, max(seconds, min(longest, MAX_FRAMES / fps)))
    except ValueError as e:
        return f"Error: {e}, and call again.", None
    job_id = "video_" + uuid.uuid4().hex[:24]
    try:
        async with _http() as client:
            resp = await client.post(f"{base}/render", json={**({"later": job_id} if story else {}), "html": html, "seconds": seconds, "fps": fps, "width": width,
                                                             "height": height, **({"accept_picture": True} if args.get("last_try") else {}),
                                                             **({"audio": tracks} if tracks else {})})
    except httpx.HTTPError as e:
        log.warning("motion render failed: %s", type(e).__name__)
        _renderer_rests_until = time.monotonic() + RENDERER_REST
        return ("Error: the motion renderer is not available right now, and the page is not at fault. Do not call "
                "this tool again for this request. Tell the user the video could not be rendered and to ask again "
                "in a few minutes, or make it with your own tools if you have them. Do not make a paid "
                "generate_video clip instead unless the user agrees."), None
    if resp.status_code == 202:
        await run_in_threadpool(
            videos.start_render, state.db, job_id=job_id, user_id=key["user_id"], key_id=key["id"], model="motion",
            source_chars=len(html), seconds=str(round(seconds)), size=f"{width}x{height}", owner=state.instance_id, ip=ip)
        _keep(_collect(state, base, job_id, now()))
        return await _wait_or_link(state, job_id, resp, seconds * fps, missing), job_id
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
    done = await run_in_threadpool(
        videos.store_render, state.db, job_id=job_id, user_id=key["user_id"], key_id=key["id"], model="motion",
        source_chars=len(html), seconds=str(round(seconds)), size=resp.headers.get("x-size", f"{width}x{height}")[:12], clip=resp.content,
        owner=state.instance_id, ip=ip, latency_ms=int((time.monotonic() - t0) * 1000))
    if not done:
        return "Error: the video could not be saved.", None
    if tracks and resp.headers.get("x-audio") != "ok":
        missing = ["sound"]
    note = _without(missing)
    try:
        wrong = str(json.loads(resp.headers.get("x-picture") or '""') or "")
    except ValueError:
        wrong = ""
    if wrong:
        log.warning("motion video sent with a bad picture: %s", wrong[:80])
        note += _known(wrong)
    try:
        errors = json.loads(resp.headers.get("x-console-errors") or "[]")
    except ValueError:
        errors = []
    errors = [e for e in errors if "ERR_BLOCKED_BY_CLIENT" not in str(e)]
    if errors:
        note += ("\nThe page logged errors while recording, and the video was still made. Tell the user only if "
                "they matter: " + "; ".join(str(e) for e in errors[:3]))
    return _ready(videos.media_link(job_id, done["completed_at"] or now()), "motion video") + note, job_id


def _seconds(value: str | None) -> str:
    try:
        return str(round(float(value or 0)))
    except (ValueError, OverflowError):
        return "0"


_ONE_PROGRAM = asyncio.Lock()      # the sandbox runs one at a time and starts anew after each


def _sandbox() -> httpx.AsyncClient:
    """The sandbox's client (a function, so tests can put a fake sandbox behind it)."""
    return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=SANDBOX_SOCKET), base_url="http://sandbox",
                             timeout=httpx.Timeout(CODE_SECONDS + 30, connect=3.0))


_RUNS: dict[int, list[float]] = {}


def _may_run(user_id: int) -> bool:
    """Counts one more program of this account, unless it used up its hour."""
    since = time.monotonic() - 3600
    for other in [u for u, runs in _RUNS.items() if runs[-1] < since]:
        del _RUNS[other]
    runs = [t for t in _RUNS.get(user_id, ()) if t >= since]
    if len(runs) >= MAX_RUNS_AN_HOUR:
        return False
    _RUNS[user_id] = [*runs, time.monotonic()]
    return True


async def _run_program(code: str) -> httpx.Response:
    await asyncio.wait_for(_ONE_PROGRAM.acquire(), CODE_QUEUE_WAIT)
    try:
        deadline = time.monotonic() + CODE_START_WAIT
        while True:
            try:
                asked = time.monotonic()
                async with _sandbox() as client, client.stream(
                        "POST", "/run", json={"code": code, "timeout": CODE_SECONDS}) as r:
                    # The program shares the sandbox with the server that answers, so the answer is not trusted either
                    body = bytearray()
                    async for part in r.aiter_raw():
                        body += part
                        if len(body) > MAX_CLIP_BYTES:
                            break
                    resp = httpx.Response(r.status_code, headers={k: r.headers.get(k, "") for k in ("x-seconds", "x-size")},
                                          content=bytes(body))
                if resp.status_code != 503 or time.monotonic() > deadline:
                    return resp
            except httpx.TransportError as e:   # it is starting again after the last program
                late = not isinstance(e, httpx.ConnectError) and time.monotonic() - asked > 2.0
                if late or time.monotonic() > deadline:
                    raise
            await asyncio.sleep(0.5)
    finally:
        _ONE_PROGRAM.release()


async def _run_code(state, key: dict, ip: str | None, args: dict) -> tuple[str, str | None]:
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        return "Error: `code` is empty. Write the full Python program and call again.", None
    if len(code) > MAX_CODE:
        return f"Error: the program is longer than {MAX_CODE} characters. Make it shorter.", None
    settings = await run_in_threadpool(state.db.get_settings)
    limit = _int(settings.get("motion_hourly_limit"), DEFAULT_HOURLY_RENDERS)
    if await run_in_threadpool(_made_this_hour, state.db, key["user_id"]) >= limit:
        return _HOURLY_LIMIT.format(limit), None
    if not _may_run(key["user_id"]):
        return (f"Error: this account ran {MAX_RUNS_AN_HOUR} programs in the last hour, the most allowed. "
                "Tell the user to try again later."), None
    t0 = time.monotonic()
    try:
        resp = await _run_program(code)
    except asyncio.TimeoutError:
        return ("Error: the sandbox is busy with other programs. Make the video another way if you can, "
                "or tell the user to try again in a few minutes."), None
    except httpx.HTTPError as e:
        log.warning("code sandbox failed: %s", type(e).__name__)
        return ("Error: the sandbox stopped before the program finished, most likely because it ran out of memory. "
                "Make the program lighter (smaller frames, frames written as they are drawn, not kept) and call again, "
                "or tell the user it could not be made."), None
    if resp.status_code != 200 or not resp.content:
        try:
            err = resp.json().get("error") or {}
        except ValueError:
            err = {}
        said = str(err.get("log") or "").strip()
        return (f"Error: {err.get('message') or f'the sandbox answered with status {resp.status_code}.'}"
                + (f"\nThe end of the program's output:\n{said[-3000:]}" if said else "") + "\nFix the program and call again."), None
    if len(resp.content) > MAX_CLIP_BYTES or resp.content[4:8] != b"ftyp":
        return "Error: the program's file is not an MP4 video of a usable size. Fix the program and call again.", None
    job_id = "video_" + uuid.uuid4().hex[:24]
    done = await run_in_threadpool(
        videos.store_render, state.db, job_id=job_id, user_id=key["user_id"], key_id=key["id"], model="motion",
        source_chars=len(code), seconds=_seconds(resp.headers.get("x-seconds")),
        size=resp.headers.get("x-size", "")[:12], clip=resp.content, owner=state.instance_id, ip=ip,
        latency_ms=int((time.monotonic() - t0) * 1000))
    if not done:
        return "Error: the video could not be saved.", None
    return _ready(videos.media_link(job_id, done["completed_at"] or now()), "video"), job_id


# An agent client (Claude Desktop) sends a new request after each of its own tool calls, so the
# per-answer limit above did not stop a model that made the same video again and again: one ask
# was rendered five times, minutes each (2026-12-17). Per ask of the person, at most this many.
PER_ASK = {VIDEO_TOOL: 2, MOTION_TOOL: 2, CODE_TOOL: 2}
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


async def run(state, key: dict, ip: str | None, call: dict, uses: dict, ask: str = "",
              media: dict | None = None) -> tuple[str, str | None]:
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
    if name == GUIDE_TOOL:
        return motion_guide.GUIDE, None
    args = parse_args(call)
    args["last_try"] = uses[name] >= MAX_USES[name]     # a bad picture goes back to the model, except the last time
    asked = str((media or {}).get("voice") or "")
    args["cast"], args["account"] = (media or {}).get("cast", {}), key["user_id"]
    if asked:                                           # the request's own choice, whatever the model wrote
        args["voice"] = asked
    work = {VIDEO_TOOL: _generate_video, CODE_TOOL: _run_code}.get(name, _render_motion)
    text, job_id = await work(state, key, ip, args)
    if job_id and work is _render_motion and not text.startswith("Error"):
        text += _voice_note(args["cast"], str(args.get("voice") or ""))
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
