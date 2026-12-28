"""Sound for motion videos (owner's report 2026-12-26: the first finished motion video was silent).

The model writes the voiceover and describes the music in its render_motion_video call; app/voice.py makes
both with the owner's speech accounts and the renderer mixes them in. No account, or a failing one, never
costs the user the picture.
"""
import base64
import importlib.util
import json
import pathlib

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from app import media_tools, voice

from .conftest import bearer
from .test_instances_admin import as_admin
from .test_media_tools import _messages, _offered, _reply, setup  # noqa: F401

K1, K2 = "sk_" + "a1" * 24, "sk_" + "b2" * 24
VOICES = [{"voice_id": "stockF", "category": "premade", "labels": {"gender": "female", "language": "en"}},
          {"voice_id": "stockM", "category": "premade", "labels": {"gender": "male", "language": "en"}},
          {"voice_id": "uzM", "category": "professional", "labels": {"gender": "male", "language": "uz"}},
          {"voice_id": "uzF", "category": "professional", "preview_url": voice.HOST + "/preview.mp3",
           "labels": {"gender": "female", "language": "uz", "age": "middle_aged", "descriptive": "soft", "use_case": "conversational"}}]
LINE = b"v" * 32_000        # two seconds
TUNE = b"m" * 16_000
NOISE = b"n" * 12_000


@pytest.fixture
def source(env, setup, monkeypatch):  # noqa: F811
    calls, fail = [], {}
    api = FastAPI()

    def refusal(key):
        code = fail.get(key)
        return JSONResponse({"detail": {"code": code, "message": "no"}},
                            status_code={"paid_plan_required": 402, "concurrent_limit_exceeded": 429}.get(code, 401)) if code else None

    @api.get("/v2/voices")
    async def voices(request: Request):
        return refusal(request.headers["xi-api-key"]) if fail.get(request.headers["xi-api-key"]) == "invalid_api_key" \
            else {"voices": VOICES}

    @api.get("/preview.mp3")
    async def preview(request: Request):
        assert "xi-api-key" not in request.headers
        return Response(NOISE, media_type="audio/mpeg")

    @api.post("/v1/text-to-speech/{voice_id}")
    async def speak(voice_id: str, request: Request):
        key, body = request.headers["xi-api-key"], await request.json()
        calls.append((key, voice_id, body["text"], body.get("language_code")))
        if fail.get(key) == "paid_plan_required" and voice_id.startswith("stock"):
            return Response(LINE, media_type="audio/mpeg")
        return refusal(key) or Response(LINE, media_type="audio/mpeg")

    @api.post("/v1/music")
    async def tune(request: Request):
        key, body = request.headers["xi-api-key"], await request.json()
        calls.append((key, "music", body["prompt"], body["music_length_ms"]))
        return refusal(key) or Response(TUNE, media_type="audio/mpeg")

    @api.post("/v1/sound-generation")
    async def noise(request: Request):
        key, body = request.headers["xi-api-key"], await request.json()
        calls.append((key, "effect", body["text"], body["duration_seconds"]))
        if "BROKEN" in body["text"]:
            return JSONResponse({"detail": {"code": "invalid_text", "message": "no"}}, status_code=422)
        assert body["model_id"] == voice.EFFECT_MODEL
        return refusal(key) or Response(NOISE, media_type="audio/mpeg")

    monkeypatch.setattr(voice, "_http", lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=api),
                                                                  base_url="http://voice"))
    for name in ("_rest", "_voices", "_cache", "_heard"):
        monkeypatch.setattr(voice, name, {})
    monkeypatch.setattr(voice, "_stock_only", set())
    env.db.set_setting("voice_keys", f"{K1}\n{K2}")
    return calls, fail


@pytest.fixture
def mixing(monkeypatch, setup):  # noqa: F811
    """A renderer that says it mixed the sound in."""
    seen = []
    app = FastAPI()

    @app.post("/render")
    async def render(request: Request):
        seen.append(await request.json())
        return Response(b"\0\0\0\x18ftypmp42", media_type="video/mp4", headers={"X-Audio": "ok" if seen[-1].get("audio") else "none"})
    monkeypatch.setattr(media_tools, "_http", lambda: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://motion"))
    return seen


def _render(env, setup, ask="motion video yasab ber", **args):  # noqa: F811
    seen, script, key, _user = setup
    script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>", **args})]), _reply("Tayyor.")]
    assert _messages(env, key, ask).status_code == 200
    return seen["bodies"][-1]["messages"][-1]["content"]


def test_the_voiceover_and_music_reach_the_renderer(env, setup, source, mixing):  # noqa: F811
    calls, _ = source
    note = _render(env, setup, seconds=6, music="calm piano", voice_language="uz",
                   voiceover=[{"at": 0.5, "text": "Salom"}, {"at": 1, "text": "Dunyo"}])
    assert "is finished" in note and "without its" not in note
    voices = [t for t in mixing[0]["audio"] if t["kind"] == "voice"]
    assert [t["at"] for t in voices] == [0.5, 2.65]                # the second line waits for the first to end
    assert base64.b64decode(voices[0]["mp3"]) == LINE
    assert [base64.b64decode(t["mp3"]) for t in mixing[0]["audio"] if t["kind"] == "music"] == [TUNE]
    assert mixing[0]["seconds"] == 6
    assert {(c[0], c[1], c[3]) for c in calls if c[1] != "music"} == {(K1, "uzF", "uz")}    # a native speaker, one voice


def test_effects_reach_the_renderer(env, setup, source, mixing):  # noqa: F811
    calls, _ = source
    note = _render(env, setup, seconds=6, effects=[
        {"text": "a boot in fresh snow", "on": "bolt", "seconds": 5}, {"text": "winter wind", "ambience": True},
        {"text": "a chime", "at": 2, "seconds": 30}, {"text": "too late", "at": 9}, {"text": " "}, 7])
    assert "is finished" in note and "without its" not in note
    assert [(t["kind"], t["at"], t["on"]) for t in mixing[0]["audio"]] == [("steps", 0, "bolt"), ("ambience", 0, ""), ("effect", 2, "")]
    assert {base64.b64decode(t["mp3"]) for t in mixing[0]["audio"]} == {NOISE}
    assert sorted(c[3] for c in calls) == [0.7, 8.0, 8.0]              # one step is short; nothing is longer than 8 s
    assert any("One single isolated footstep" in c[2] for c in calls)


def test_a_missing_effect_is_told_and_costs_nothing_else(env, setup, source, mixing):  # noqa: F811
    note = _render(env, setup, seconds=6, effects=[{"text": "BROKEN"}, {"text": "wind", "ambience": True}])
    assert "without its sound effects (some of them)" in note
    assert [t["kind"] for t in mixing[0]["audio"]] == ["ambience"]


def test_a_longer_voiceover_makes_the_video_longer(env, setup, source, mixing):  # noqa: F811
    _render(env, setup, seconds=3, voiceover=[{"at": 0, "text": "bir"}, {"at": 2, "text": "ikki"}])
    assert mixing[0]["seconds"] == pytest.approx(4.7, abs=0.11)


def test_a_voiceover_past_the_limit_is_sent_back_before_rendering(env, setup, source, mixing):  # noqa: F811
    note = _render(env, setup, seconds=10, voiceover=[{"at": 29, "text": "kech"}])
    assert note.startswith("Error: the voiceover ends at 31.0 s") and not mixing
    calls, _ = source
    before = len(calls)
    setup[0]["bodies"].clear()
    note = _render(env, setup, ask="boshqa video yasa", voiceover=[{"at": 0, "text": "a" * 700}])
    assert "too long" in note and len(calls) == before              # nothing was bought for it


def test_the_second_key_speaks_every_line_when_the_first_is_out_of_credit(env, setup, source, mixing):  # noqa: F811
    calls, fail = source
    fail[K1] = "quota_exceeded"
    note = _render(env, setup, voiceover=[{"at": 0, "text": "bir"}, {"at": 3, "text": "ikki"}])
    assert "without its" not in note and len(mixing[0]["audio"]) == 2
    assert {c[2] for c in calls if c[0] == K2} == {"bir", "ikki"}
    calls.clear()
    _render(env, setup, ask="yana video yasa", voiceover=[{"at": 0, "text": "uch"}])
    assert {c[0] for c in calls} == {K2}                             # the empty key rests


def test_a_free_account_speaks_with_a_stock_voice_and_makes_no_music(env, setup, source, mixing):  # noqa: F811
    calls, fail = source
    env.db.set_setting("voice_keys", K2)
    fail[K2] = "paid_plan_required"
    note = _render(env, setup, music="calm", voice="male", voice_language="uz", voiceover=[{"at": 0, "text": "bir"}])
    assert [c[1] for c in calls] == ["uzM", "stockM"]
    assert [t["kind"] for t in mixing[0]["audio"]] == ["voice"] and "without its music" in note


def test_the_music_is_longer_than_the_clip(env, setup, source, mixing):  # noqa: F811
    calls, _ = source
    _render(env, setup, seconds=8, music="calm")
    assert calls[0][3] == 13_000 and "no fade out" in calls[0][2]      # it fades by itself in its last 3-4 s


def test_a_busy_account_is_asked_again(env, setup, source, mixing, monkeypatch):  # noqa: F811
    calls, fail = source
    waits = []

    async def sleep(s):
        waits.append(s)
        fail.clear()
    monkeypatch.setattr(voice, "_pause", sleep)
    fail[K1] = "concurrent_limit_exceeded"
    assert "without its" not in _render(env, setup, voiceover=[{"at": 0, "text": "bir"}])
    assert waits == [voice.BUSY_WAITS[0]] and {c[0] for c in calls} == {K1}


def test_a_failed_source_still_gives_the_picture(env, setup, source, mixing):  # noqa: F811
    _, fail = source
    fail[K1] = fail[K2] = "invalid_api_key"
    note = _render(env, setup, music="calm", voiceover=[{"at": 0, "text": "bir"}])
    assert "is finished" in note and "without its sound" in note
    assert "audio" not in mixing[0]
    assert K1 not in note and "elevenlabs" not in note.lower()


def test_a_renderer_that_did_not_mix_is_reported(env, setup, source):  # noqa: F811
    # The plain fake renderer sends no X-Audio, like one that was not updated
    assert "without its sound" in _render(env, setup, voiceover=[{"at": 0, "text": "bir"}])


def test_a_page_fixed_and_rendered_again_does_not_pay_twice(env, setup, source):  # noqa: F811
    calls, _ = source
    seen, script, key, _user = setup
    line = {"music": "calm", "voiceover": [{"at": 0, "text": "bir"}]}
    script += [_reply(calls=[("render_motion_video", {"html": "BROKEN", **line})]),
               _reply(calls=[("render_motion_video", {"html": "<p>fixed</p>", **line})]), _reply("ok")]
    assert _messages(env, key, "motion video yasa").status_code == 200
    assert len(seen["renders"]) == 2 and len(calls) == 2


def test_sound_is_offered_only_with_a_key(env, setup, source):  # noqa: F811
    seen, script, key, _user = setup

    def tool():
        script.append(_reply("Qanday video?"))
        assert _messages(env, key, "motion video yasa").status_code == 200
        assert "render_motion_video" in _offered(seen["bodies"][-1])
        return next(t["function"] for t in seen["bodies"][-1]["tools"] if t["function"]["name"] == "render_motion_video")
    assert {"voiceover", "music", "effects"} <= set(tool()["parameters"]["properties"])
    assert "elevenlabs" not in json.dumps(tool()).lower()
    env.db.set_setting("voice_keys", "")
    silent = tool()
    assert not {"voiceover", "music", "effects"} & set(silent["parameters"]["properties"]) and "voiceover" not in silent["description"]


def test_odd_voiceovers_are_read(env):
    assert media_tools._lines({"voiceover": "Salom"}) == [{"at": None, "text": "Salom", "by": "", "voice": "female"}]
    read = media_tools._lines({"voice": "male", "voiceover": [{"at": "x", "text": "a"}, {"at": float("nan"), "text": "b"}, {"text": " "}, 5]})
    assert [(x["at"], x["text"], x["voice"]) for x in read] == [(None, "a", "male"), (None, "b", "male")]


# --- which voice -------------------------------------------------------------------------------------------------------
def _uz(i, gender="male", use="narrative_story", **more):
    return {"voice_id": i, "category": "professional", "labels": {"gender": gender, "language": "uz", "use_case": use, **more}}


def test_the_narrator_changes_from_video_to_video():
    """Owner, 2026-12-28: every video had the same voices, though the account has others."""
    voices = [_uz("a"), _uz("b"), _uz("c"), _uz("d", use="conversational"), _uz("f", "female"), *VOICES[:2]]
    heard = []
    for _ in range(8):
        heard.append(voice.choose(voices, "male", "uz", False, heard=heard))
    assert set(heard[:4]) == {"a", "b", "c", "d"} and heard[4:] == heard[:4]        # everyone, then again in turn
    assert {voice.choose(voices, "male", "uz", False, style="talk") for _ in range(20)} == {"d"}
    assert {voice.choose(voices, "male", "uz", False, style="story") for _ in range(40)} == {"a", "b", "c"}
    assert voice.choose(voices, "male", "uz", False, style="talk", heard=["d"]) != "d"      # variety before the style
    assert voice.choose(voices, "female", "uz", False, heard=["f"]) == "f"                  # the only one
    warrior = {"voice_id": "w", "category": "premade", "labels": {"gender": "male", "use_case": "characters_animation"}}
    assert {voice.choose([warrior, VOICES[1]], "male", "en", False) for _ in range(20)} == {"stockM"}


def test_an_id_says_nothing_of_the_source_and_stays():
    ids = [voice.public_id(v) for v in VOICES]
    assert len(set(ids)) == 4 and all(map(voice.is_id, ids)) and ids[3].startswith("uz-female-")
    assert voice.public_id({"voice_id": "x", "labels": {"language": "<b>", "gender": "?"}}).startswith("en-neutral-")
    assert not voice.is_id("male") and not voice.is_id(None)


def test_the_second_video_of_an_account_sounds_different(env, setup, source, mixing, monkeypatch):  # noqa: F811
    calls, _ = source
    monkeypatch.setitem(globals(), "VOICES", [*VOICES, _uz("uzF2", "female")])
    notes = [_render(env, setup, ask=f"{n}-motion video yasa", voice_language="uz", voiceover=[f"gap {n}"]) for n in range(4)]
    said = [c[1] for c in calls]
    assert set(said[:2]) == {"uzF", "uzF2"} and said[2:] == said[:2]
    assert voice.public_id(_uz(said[0])).split("-")[2] in notes[0] and "uzF" not in notes[0]


def test_a_page_made_again_keeps_its_voice(env, setup, source, monkeypatch):  # noqa: F811
    calls, _ = source
    monkeypatch.setitem(globals(), "VOICES", [*VOICES, *(_uz(f"uz{n}", "female") for n in range(9))])
    _seen, script, key, _user = setup
    line = {"voice_language": "uz", "voiceover": ["bir", {"text": "ikki", "by": "Laylo", "voice": "girl"}]}
    script += [_reply(calls=[("render_motion_video", {"html": "BROKEN", **line})]),
               _reply(calls=[("render_motion_video", {"html": "<p>fixed</p>", **line})]), _reply("ok")]
    assert _messages(env, key, "motion video yasa").status_code == 200
    assert len(calls) == 2 and len({c[1] for c in calls}) == 2


def test_a_voice_is_chosen_by_the_request(env, setup, source, mixing):  # noqa: F811
    calls, _ = source
    seen, script, key, _user = setup
    want = voice.public_id(VOICES[2])
    ask = {"model": "claude", "max_tokens": 50, "messages": [{"role": "user", "content": "motion video yasa"}]}
    model = env.client.get("/v1/models", headers=bearer(key)).json()["data"][0]["id"]
    for path, body, headers in (("/v1/chat/completions", {"sf_voice": want}, {}), ("/v1/chat/completions", {}, {"X-SF-Voice": want.upper()}),
                                ("/v1/messages", {"sf_voice": want}, {})):
        calls.clear()
        script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>", "voice": "female", "voiceover": [f"gap {path} {headers}"]})]),
                   _reply("Tayyor.")]
        said = [{"role": "user", "content": f"motion video yasa: {path} {headers}"}]
        r = env.client.post(path, json={**ask, "model": model, "messages": said, **body}, headers={**bearer(key), **headers})
        assert r.status_code == 200, r.text
        assert [c[1] for c in calls] == ["uzM"]
        assert all("sf_voice" not in b for b in seen["bodies"])
        tool = next(t["function"] for t in seen["bodies"][-1]["tools"] if t["function"]["name"] == "render_motion_video")
        assert "voice" not in tool["parameters"]["properties"]
    before = len(seen["bodies"])
    for stream in (False, True):
        r = env.client.post("/v1/chat/completions", json={**ask, "model": model, "sf_voice": "uz-male-0000", "stream": stream}, headers=bearer(key))
        assert r.status_code == 400 and r.json()["error"]["code"] == "voice_not_found" and "/v1/voices" in r.text
    assert len(seen["bodies"]) == before                                        # nothing was asked of the model


def test_the_model_picks_a_voice_by_its_id(env, setup, source, mixing):  # noqa: F811
    calls, _ = source
    uz, stock = voice.public_id(VOICES[2]), voice.public_id(VOICES[1])
    note = _render(env, setup, voice=uz, voiceover=["bir", {"text": "ikki", "by": "Ali", "voice": stock}])
    assert {c[2]: c[1] for c in calls} == {"bir": "uzM", "ikki": "stockM"} and uz in note
    assert [t["pitch"] for t in mixing[0]["audio"]] == [1.0, 1.0]
    tool = next(t["function"] for t in setup[0]["bodies"][-1]["tools"] if t["function"]["name"] == "render_motion_video")
    listed = json.dumps(tool)
    assert uz in listed and stock in listed and "uzM" not in listed and "stockM" not in listed


def test_a_chosen_voice_that_cannot_speak_is_told(env, setup, source, mixing):  # noqa: F811
    _, fail = source
    env.db.set_setting("voice_keys", K2)
    fail[K2] = "paid_plan_required"
    want = voice.public_id(VOICES[2])
    note = _render(env, setup, voice=want, voice_language="uz", voiceover=["bir"])
    assert f"({want}) could not speak now" in note and voice.public_id(VOICES[1]) in note


def test_the_list_of_voices(env, setup, source):  # noqa: F811
    key = setup[2]
    get = lambda path: env.client.get(path, headers=bearer(key))   # noqa: E731
    r = get("/v1/voices")
    assert r.status_code == 200 and len(r.json()["data"]) == 4
    for secret in ("stockF", "uzF", "preview", "xi-", "elevenlabs", K1):
        assert secret not in r.text
    first = r.json()["data"][0]
    assert first == {"id": voice.public_id(VOICES[3]), "object": "voice", "language": "uz", "gender": "female", "age": "middle aged",
                     "tone": "soft", "use": "conversational", "native": True, "sample": f"/v1/voices/{first['id']}/sample"}
    assert [v["id"] for v in get("/v1/voices?language=uz&gender=male").json()["data"]] == [voice.public_id(VOICES[2])]
    heard = get(first["sample"])
    assert heard.status_code == 200 and heard.content == NOISE and heard.headers["content-type"] == "audio/mpeg"
    assert get("/v1/voices/uz-male-0000/sample").status_code == 404
    assert get(f"/v1/voices/{voice.public_id(VOICES[2])}/sample").status_code == 404     # it has none
    assert env.client.get("/v1/voices").status_code == 401
    env.db.set_setting("voice_keys", "")
    assert get("/v1/voices").json()["data"] == []


def test_keys_are_pasted_with_labels_and_never_returned(env):
    as_admin(env)
    put = lambda **b: env.client.put("/portal/admin/settings", headers={"X-SF-CSRF": "1"}, json=b)   # noqa: E731
    # A one-line password field drops the line break between two pasted lines
    r = put(voice_keys=f"API key 1: {K1}API key 2: {K2}")
    assert r.status_code == 200 and r.json()["voice_keys_count"] == 2 and K1 not in r.text
    assert voice.find_keys(env.db.get_settings()["voice_keys"]) == [K1, K2]
    put(voice_keys="")
    assert env.client.get("/portal/admin/settings").json()["voice_keys_count"] == 2
    assert put(voice_keys="hf_something").status_code == 400
    assert put(clear_voice_keys=True).json()["voice_keys_count"] == 0


def _renderer():
    pytest.importorskip("aiohttp")
    pytest.importorskip("playwright")
    path = pathlib.Path(__file__).resolve().parents[2] / "docker" / "motion" / "render.py"
    spec = importlib.util.spec_from_file_location("motion_render", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_renderer_checks_and_mixes_the_tracks():
    r = _renderer()
    b64 = base64.b64encode(b"mp3").decode()
    job = r.parse({"html": "<p>x</p>", "audio": [{"kind": "voice", "at": 1.5, "mp3": b64}, {"kind": "music", "at": 0, "mp3": b64}]})
    assert [t["data"] for t in job["audio"]] == [b"mp3", b"mp3"] and r.parse({"html": "x"})["audio"] == []
    graph = r.audio_filter(job["audio"], 6)
    assert "adelay=1500:all=1[a1]" in graph and "loudnorm=I=-29" in graph and "amix=inputs=2" in graph
    assert "loudnorm=I=-17" in r.audio_filter(job["audio"][1:], 6)
    for bad in ("x", [5], [{"kind": "voice", "at": 1, "mp3": "%%"}], [{"kind": "x", "at": 1, "mp3": b64}],
                [{"kind": "voice", "at": 99, "mp3": b64}], [{"kind": "voice", "at": 0, "mp3": b64}] * 25):
        with pytest.raises(r.RenderError):
            r.parse({"html": "x", "audio": bad})


def test_a_footstep_is_heard_at_every_landing():
    r = _renderer()
    steps = [{"t": 0.5, "name": "bolt", "power": 1}, {"t": 1.0, "name": "bolt"}, {"t": 1.02, "name": "bolt"}, {"t": -1, "name": "bolt"},
             {"t": 0.7, "name": "momiq", "power": 9}, {"x": 1}, 5]
    assert r.landings(steps, "bolt") == [(0.5, 1.0), (1.0, 1.0)]        # two feet at once are one sound
    assert r.landings(steps, "momiq") == [(0.7, 1.0)] and len(r.landings(steps, "nobody")) == 3 and r.landings(None, "x") == []
    track = {"kind": "steps", "at": 0, "on": "bolt", "level": {"max": -20.0}}
    graph = r.audio_filter([track], 6, steps)
    assert "asplit=2" in graph and "adelay=500:all=1" in graph and "adelay=1000:all=1" in graph and "volume=9.0dB" in graph
    assert "anullsrc" in r.audio_filter([track], 6, [])                  # nobody walks: silence, not an error
    quiet = r.audio_filter([{"kind": "ambience", "at": 0, "on": "", "level": {"mean": -20.0}}], 6)
    assert "volume=-11.0dB" in quiet and "afade=t=out:st=5.200" in quiet


def test_a_broken_picture_is_recognised():
    r = _renderer()
    w, h = r.LOOK_W, r.LOOK_H
    flat = bytes([120, 130, 140]) * (w * h)
    fog = b"".join(bytes([150 + (x * 12) // w] * 3) for _ in range(h) for x in range(w))
    scene = lambda k: b"".join(bytes([(x * 5 + k * 9) % 256, (y * 7) % 256, 60]) for y in range(h) for x in range(w))   # noqa: E731
    moving = [scene(k) for k in range(8)]
    assert "flat colour" in r.judge([flat] * 8, False)
    assert "cannot be seen" in r.judge([fog] * 8, True) and "cannot be seen" not in r.judge([fog] * 8, False)
    assert "nothing moves" in r.judge([scene(0)] * 8, False)
    assert r.judge(moving, True) == "" and r.judge([], True) == ""
    assert r.judge([flat, *moving[1:]], True) == ""                       # it may begin with an empty picture
    seen = [(t, [{"name": "bolt", "seen": t < 1, "tall": 0.4}, {"name": "momiq", "seen": True, "tall": 0.2}]) for t in (0.5, 3, 5)]
    assert '"bolt" is outside the picture at 3.0, 5.0 s' in r.lost(seen)
    assert "too small" in r.lost([(t, [{"name": "bolt", "seen": True, "tall": 0.01}]) for t in (1, 2, 3)])
    assert r.lost([(1, []), (2, [])]) == "" and r.lost([(1, [{"name": "b", "seen": True, "tall": 0.4}])]) == ""
