"""Sound for motion videos: a narrator's lines, background music and sound effects (owner's call 2026-12-26).

The motion renderer records a silent page. The chat model writes the narration and describes the music in the
same render_motion_video call (app/media_tools.py); this module turns both into MP3 with the owner's own speech
accounts and the renderer lays them under the clip. Keys are the setting `voice_keys` (entered in the admin
settings, never returned), asked in order: one that is out of credit or refused rests and the next one answers.

Measured 2026-12-26: a 55-character Uzbek line takes 3 s to make, lasts 4.5 s and costs 22 credits; 12 s of
music takes 5 s and costs about 117. A free account has no music and only the stock voices.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time

import httpx

log = logging.getLogger("gateway.voice")

HOST = "https://api.elevenlabs.io"
MODEL = "eleven_v4"                 # the one that speaks Uzbek, Russian and English
FORMAT, BYTES_PER_SECOND = "mp3_44100_128", 16_000      # constant bit rate: the size gives the length
MAX_LINES = 12
# Who speaks a line: the voice's gender and age, and how much higher it is played (there are no children's voices)
KINDS = {"female": ("female", "", 1.0), "male": ("male", "", 1.0), "girl": ("female", "young", 1.16), "boy": ("female", "young", 1.08),
         "old woman": ("female", "old", 0.96), "old man": ("male", "old", 0.96)}
EFFECT_MODEL = "eleven_text_to_sound_v3"    # v2, still the default there, is switched off on 2027-03-01
MAX_EFFECTS = 6                     # different sounds in one video; 40 credits a second
MAX_CHARS = 600                     # of narration in one video; 30 s hold about 360
AT_ONCE = 3                         # requests in flight for one video (the accounts' own limit is low)
BUSY_WAITS = (1.5, 3.0, 5.0)        # the account's few parallel requests are taken: ask again after these
MUSIC_TAIL = 5.0                    # a track fades out by itself in its last 3-4 s; the clip must end before that
KEY_REST = 1800.0                   # a key without credit, or refused
VOICES_FOR = 3600.0
STEADY = "Instrumental, no vocals. Steady background loop at an even level, no slow intro, no ending, no fade out."
CACHE_FOR, CACHE_MAX = 1800.0, 64   # a page fixed and rendered again does not pay for the same sound twice
_KEY = re.compile(r"sk_[0-9a-f]{40,64}")

_rest: dict[str, float] = {}
_stock_only: set[str] = set()       # keys whose plan refuses library voices
_voices: dict[str, tuple[float, list[dict]]] = {}
_cache: dict[tuple, tuple[float, bytes]] = {}


_pause = asyncio.sleep             # replaced in tests


class VoiceError(RuntimeError):
    """No sound. The text never holds the key or the source's name."""


def find_keys(text) -> list[str]:
    """The keys in whatever was pasted (two lines, with or without labels), in order."""
    return list(dict.fromkeys(_KEY.findall(str(text or ""))))


def _id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def _usable(settings: dict) -> list[str]:
    return [k for k in find_keys(settings.get("voice_keys")) if time.monotonic() >= _rest.get(_id(k), 0.0)]


def ready(settings: dict) -> bool:
    return bool(_usable(settings))


def _http() -> httpx.AsyncClient:
    """The client (a function, so tests can put a fake source behind it)."""
    return httpx.AsyncClient(base_url=HOST, timeout=httpx.Timeout(60.0, connect=8.0))


def _remember(digest: tuple, sound: bytes) -> bytes:
    t = time.monotonic()
    for k in [k for k, (at, _) in _cache.items() if t - at > CACHE_FOR]:
        _cache.pop(k, None)
    while len(_cache) >= CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    _cache[digest] = (t, sound)
    return sound


def _code(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        return ""
    return str(detail.get("code") or detail.get("status") or "") if isinstance(detail, dict) else ""


async def _ask(client: httpx.AsyncClient, key: str, path: str, body: dict, digest: tuple) -> bytes:
    hit = _cache.get(digest)
    if hit and time.monotonic() - hit[0] < CACHE_FOR:
        return hit[1]
    for wait in (*BUSY_WAITS, None):
        try:
            resp = await client.post(path, json=body, headers={"xi-api-key": key}, params={"output_format": FORMAT})
        except httpx.HTTPError as e:
            raise VoiceError(type(e).__name__) from None
        if resp.status_code != 429 or wait is None or _code(resp) == "quota_exceeded":
            break
        await _pause(wait)
    if resp.status_code == 200 and resp.content:
        return _remember(digest, resp.content)
    code = _code(resp)
    if code == "paid_plan_required":
        _stock_only.add(_id(key))
    elif resp.status_code == 401 or code in ("invalid_api_key", "quota_exceeded"):
        _rest[_id(key)] = time.monotonic() + KEY_REST
    raise VoiceError(code or f"status {resp.status_code}")


async def _voice_list(client: httpx.AsyncClient, key: str) -> list[dict]:
    hit = _voices.get(_id(key))
    if hit and time.monotonic() - hit[0] < VOICES_FOR:
        return hit[1]
    try:
        resp = await client.get("/v2/voices", params={"page_size": 100}, headers={"xi-api-key": key})
        found = resp.json().get("voices") if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        raise VoiceError(type(e).__name__) from None
    if not found:
        if resp.status_code == 401 or _code(resp) == "invalid_api_key":
            _rest[_id(key)] = time.monotonic() + KEY_REST
        raise VoiceError(_code(resp) or "no voices")
    _voices[_id(key)] = (time.monotonic(), found)
    return found


def choose(voices: list[dict], gender: str, language: str, stock_only: bool) -> str | None:
    """A native speaker of the language when the account has one, else a stock voice; the asked gender first."""
    def rank(v: dict) -> tuple:
        labels = v.get("labels") or {}
        stock = v.get("category") == "premade"
        native = not stock and labels.get("language") == language
        return (0 if native else 1 if stock else 2, 0 if labels.get("gender") == gender else 1)
    fit = [v for v in voices if v.get("voice_id") and (v.get("category") == "premade" or not stock_only)]
    return min(fit, key=rank)["voice_id"] if fit else None


def cast(voices: list[dict], people: list[tuple[str, str]], language: str, stock_only: bool) -> dict[str, str]:
    """A voice for everyone who speaks, (name, kind) -> {name: voice id}; "" is the narrator, who chooses first.
    Two people share a voice only when the account has no other of that gender."""
    out: dict[str, str] = {}
    for name, kind in sorted(dict(reversed(people)).items(), key=lambda p: bool(p[0])):
        gender, age, _ = KINDS[kind]
        if not name:
            found = choose(voices, gender, language, stock_only)
        else:
            def rank(v: dict) -> tuple:
                labels = v.get("labels") or {}
                return (labels.get("gender") != gender, v["voice_id"] in out.values(),
                        bool(age) and str(labels.get("age") or "").replace("_", " ") != age,
                        v.get("category") == "premade" or labels.get("language") != language)
            fit = [v for v in voices if v.get("voice_id") and (v.get("category") == "premade" or not stock_only)]
            found = min(fit, key=rank)["voice_id"] if fit else None
        if found:
            out[name] = found
    return out


async def narrate(settings: dict, lines: list[str], *, gender: str = "female", language: str = "",
                  speakers: list[tuple[str, str]] | None = None) -> list[bytes]:
    """One MP3 per line. `speakers`: (name, kind) of each line, "" for the narrator; without it one voice reads all.
    When a key fails, the next one speaks every line."""
    people = speakers or [("", gender)] * len(lines)
    last = "no key"
    async with _http() as client:
        for key in _usable(settings):
            for _ in range(2):      # again with a stock voice when the plan refuses the first one
                stock_only = _id(key) in _stock_only
                try:
                    voices = cast(await _voice_list(client, key), people, language, stock_only)
                    if not voices:
                        raise VoiceError("no voices")
                    gate = asyncio.Semaphore(AT_ONCE)

                    async def say(text: str, who: str) -> bytes:
                        voice = voices[who]
                        body = {"text": text, "model_id": MODEL, **({"language_code": language} if language else {})}
                        async with gate:
                            return await _ask(client, key, f"/v1/text-to-speech/{voice}", body,
                                              ("line", voice, language, text))
                    done = await asyncio.gather(*(say(t, who) for t, (who, _) in zip(lines, people)), return_exceptions=True)
                    for d in done:
                        if isinstance(d, BaseException):
                            raise d
                    return done
                except VoiceError as e:
                    last = str(e)
                    log.warning("narration failed on key %s: %s", _id(key), last)
                    if stock_only or _id(key) not in _stock_only:
                        break
    raise VoiceError(last)


async def music(settings: dict, prompt: str, seconds: float) -> bytes:
    """An instrumental track longer than the clip, which the renderer cuts and fades out. Asked for exactly as
    long as the clip, the music was gone 3 s before the end (first Codex video, 2026-12-26)."""
    last = "no key"
    length = int((max(seconds, 5.0) + MUSIC_TAIL) * 1000)
    async with _http() as client:
        for key in _usable(settings):
            if _id(key) in _stock_only:
                last = "paid_plan_required"
                continue
            try:
                return await _ask(client, key, "/v1/music", {"prompt": f"{prompt}. {STEADY}",
                                                             "music_length_ms": length}, ("music", prompt, length))
            except VoiceError as e:
                last = str(e)
                log.warning("music failed on key %s: %s", _id(key), last)
    raise VoiceError(last)


# What each kind of effect is asked for: (words added, seconds when none are given, longest, a loop)
_EFFECTS = {"effect": ("", 1.5, 8.0, False),
            "steps": ("One single isolated footstep, one short sound, close microphone, dry, no voice, no music", 0.7, 0.7, False),
            "ambience": ("Quiet steady background ambience, no voice, no music", 8.0, 8.0, True)}


async def effect(settings: dict, kind: str, text: str, seconds: float | None = None) -> bytes:
    """One sound effect: "effect" happens once, "steps" is a single footstep, "ambience" is the place's own sound."""
    words, usual, longest, loop = _EFFECTS[kind]
    long = round(min(max(seconds or usual, 0.5), longest), 1)
    body = {"text": f"{text}. {words}" if words else text, "model_id": EFFECT_MODEL, "duration_seconds": long,
            "prompt_influence": 0.5, **({"loop": True} if loop else {})}
    last = "no key"
    async with _http() as client:
        for key in _usable(settings):
            try:
                return await _ask(client, key, "/v1/sound-generation", body, ("effect", kind, text, long))
            except VoiceError as e:
                last = str(e)
                log.warning("sound effect failed on key %s: %s", _id(key), last)
    raise VoiceError(last)


def length(sound: bytes) -> float:
    return len(sound) / BYTES_PER_SECOND


def lay_out(lines: list[tuple[float | None, bytes]]) -> tuple[list[tuple[float, bytes]], float]:
    """Start times that never overlap (a line waits for the one before it; one without a time follows it after a
    breath), and when the last one ends. The lines keep their order when their times allow it."""
    out, end, before, timed = [], 0.0, 0.0, []
    for at, sound in lines:
        before = before if at is None else at
        timed.append((before, at is None, sound))
    for at, follows, sound in sorted(timed, key=lambda x: x[0]):
        start = max(at, end + (0.4 if follows else 0.15) if out else 0.4 if follows else 0.0)
        out.append((round(start, 2), sound))
        end = start + length(sound)
    return out, end
