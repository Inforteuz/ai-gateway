"""3D stories (2026-12-28, owner: "Ssenariy berilsa hattoki diktor ham bo'lishi va voqealik tasvirlansa yaxshi bajara olishi
kerak"): ready characters that act (docker/motion/studio/actors.js), a narrator and the characters' own voices, and clips
drawn in the background, because a story takes longer to draw than a chat answer may last."""
import asyncio
import base64
import json
import math
import re
import shutil
import struct
import subprocess
import time

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from app import media_tools, motion_guide, videos, voice

from .test_media_tools import _messages, _reply, setup  # noqa: F401
from .test_motion_sound import _renderer
from .test_motion_studio import FOLDER, KIT, PAGE

ACTORS = (FOLDER / "actors.js").read_text()
CLIP = b"\0\0\0\x18ftypmp42"


# --- the guide and the characters -------------------------------------------------------------------------------------
def test_every_action_and_character_of_the_guide_exists():
    verbs = set(re.findall(r'(?:^|[{,])\s*"?([a-z][a-z ]*?)"?: \["', ACTORS[ACTORS.index("const VERBS"):ACTORS.index("const SAME")], re.M))
    acting = motion_guide.GUIDE.split("## Acting")[1].split("## Film")[0]
    told = set(re.findall(r'do: "([a-z ]+)"', motion_guide.GUIDE))
    for line in ("Going", "Body", "Hands", "Head", "Feelings"):
        words = re.search(rf"^- {line}[^\n]*?: ([a-z, ]+)\.", acting, re.M)[1]
        told |= {w.strip() for w in words.split(",")}
    assert len(told) > 45 and told <= verbs, told - verbs
    people = motion_guide.GUIDE.split("## Characters")[1].split("## Acting")[0]
    for kind in re.findall(r'"([a-z ]+)"', people.split("Options:")[0] + people.split("Animals:")[1].split(": color")[0]):
        assert re.search(rf'"?\b{kind}"?: \{{', ACTORS), kind
    for option in ("doppi", "scarf", "cap", "straw", "ponytail", "braids", "bun", "curly", "bald", "chopon", "robe", "coat", "dress"):
        assert f'"{option}"' in people and f'"{option}"' in ACTORS, option
    film = KIT[KIT.index("const SIZES"):KIT.index("let film = null")]
    for word in ("wide", "full", "medium", "close", "detail", "three quarter", "front", "left", "right", "back", "over shoulder"):
        assert f'"{word}"' in motion_guide.GUIDE and re.search(rf'"?\b{word}"?: ', film), word


def test_all_parts_of_the_kit_are_valid_javascript(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for file in FOLDER.glob("*.js"):
        copy = tmp_path / (file.stem + ".mjs")
        copy.write_text(file.read_text())
        done = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True, timeout=20)
        assert done.returncode == 0, (file.name, done.stderr)


def test_a_body_is_one_closed_skin(tmp_path):
    """Sculpted from parts: no holes, and every point follows bones with weights that add up."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    (tmp_path / "sculpt.mjs").write_text((FOLDER / "sculpt.js").read_text())
    (tmp_path / "t.mjs").write_text("""import { sculpt } from "./sculpt.mjs";
        const m = sculpt([{ a: [0, 0, 0], b: [0, 1, 0], ra: .2, rb: .15, bone: 0, color: [1, 0, 0] }, { a: [0, 1, 0], b: [.5, 1.4, 0], ra: .15, rb: .1, bone: 1, color: [0, 1, 0] }], .03, .08);
        const e = new Map(); for (let i = 0; i < m.index.length; i += 3) for (let k = 0; k < 3; k++) { const a = m.index[i + k], b = m.index[i + (k + 1) % 3], q = a < b ? a + "," + b : b + "," + a; e.set(q, (e.get(q) || 0) + 1); }
        let off = 0, bad = 0; for (let i = 0; i < m.skinWeight.length; i += 4) { const s = m.skinWeight[i] + m.skinWeight[i + 1] + m.skinWeight[i + 2] + m.skinWeight[i + 3]; if (Math.abs(s - 1) > .01) off++; }
        for (const x of m.position) if (!Number.isFinite(x)) bad++;
        console.log(JSON.stringify({ open: [...e.values()].filter((n) => n !== 2).length, off, bad, n: m.position.length / 3 }));""")
    done = subprocess.run([node, str(tmp_path / "t.mjs")], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["n"] > 300 and (got["open"], got["off"], got["bad"]) == (0, 0, 0)


# --- who speaks -------------------------------------------------------------------------------------------------------
def _v(i, gender, age="young", language=None):
    return {"voice_id": i, "category": "professional" if language else "premade", "labels": {"gender": gender, "age": age, "language": language}}


def test_everyone_has_a_voice_of_their_own():
    voices = [_v("uzF", "female", language="uz"), _v("f1", "female", "middle_aged"), _v("f2", "female"), _v("m1", "male"), _v("m2", "male", "old")]
    people = [("", "female"), ("Laylo", "girl"), ("bobo", "old man"), ("", "female"), ("Ali", "male"), ("Laylo", "girl")]
    assert voice.cast(voices, people, "uz", False) == {"": "uzF", "Laylo": "f2", "bobo": "m2", "Ali": "m1"}
    assert voice.cast(voices[1:2], people, "uz", True) == dict.fromkeys(("", "Laylo", "bobo", "Ali"), "f1")     # better than silence
    assert voice.cast([], people, "uz", False) == {}


def test_lines_follow_each_other_when_no_time_is_given():
    second = b"x" * voice.BYTES_PER_SECOND
    placed, end = voice.lay_out([(None, second), (None, second), (5.0, second), (None, second)])
    assert [at for at, _ in placed] == [0.4, 1.8, 5.0, 6.4] and end == 7.4


def test_a_character_keeps_one_voice_and_the_narrator_another():
    lines = media_tools._lines({"voice": "male", "voiceover": [
        {"text": "Bir bor ekan."}, {"text": "Salom, bobo!", "by": "Laylo", "voice": "girl"}, {"text": "Kel, qizim.", "by": "bobo", "voice": "old man"},
        {"text": "Rahmat!", "by": "Laylo"}, {"text": "Tamom.", "by": "Diktor", "voice": "nobody"}]})
    assert [(x["by"], x["voice"]) for x in lines] == [("", "male"), ("Laylo", "girl"), ("bobo", "old man"), ("Laylo", "girl"), ("", "male")]
    note = media_tools.functions({"motion": True, "sound": True}, {})[0]["function"]
    assert "always have a narrator" in note["description"] and "every event in the order given" in note["description"]
    assert note["parameters"]["properties"]["voiceover"]["items"]["required"] == ["text"]


def test_the_lips_get_the_loudness_of_the_words():
    r = _renderer()
    loud = b"".join(struct.pack("<h", int(9000 * math.sin(i / 4) * (i // 2000 % 2))) for i in range(16000))
    shape = r.envelope(loud)
    assert len(shape) == 50 and max(shape) > 0.8 and shape[2] == 0 and all(0 <= x <= 1 for x in shape)
    assert r.envelope(bytes(8000)) == [] and r.envelope(b"") == []
    b64 = base64.b64encode(b"mp3").decode()
    job = r.parse({"html": "x", "later": "video_abc12345", "audio": [{"kind": "voice", "at": 0, "by": "Laylo", "pitch": 1.16, "mp3": b64}]})
    assert job["later"] == "video_abc12345" and job["audio"][0]["by"] == "Laylo"
    graph = r.audio_filter(job["audio"], 5)
    assert "asetrate=51156" in graph and "atempo=0.8621" in graph               # higher, not shorter
    with pytest.raises(r.RenderError):
        r.parse({"html": "x", "later": "../etc"})


def test_somebody_elses_shot_does_not_count():
    r = _renderer()
    seen = [(1, [{"name": "a", "seen": True, "tall": 0.4}]), (3, [{"name": "a", "seen": True, "tall": 0.4}]), (5, [{"name": "b", "seen": False, "tall": 0.4}])]
    assert '"b" is outside the picture at 5.0 s' in r.lost(seen)


# --- drawn in the background -------------------------------------------------------------------------------------------
@pytest.fixture
def slow(env, setup, monkeypatch):  # noqa: F811
    """A renderer that takes a story, and answers for it as `state` says."""
    app, state = FastAPI(), {"jobs": [], "polls": 0, "ready_after": 2, "error": None, "ahead": 0}

    @app.post("/render")
    async def render(request: Request):
        state["jobs"].append(await request.json())
        return JSONResponse({"id": state["jobs"][-1]["later"], "ahead": state["ahead"]}, status_code=202)

    @app.get("/render/{job_id}")
    async def later(job_id: str):
        state["polls"] += 1
        if state["polls"] <= state["ready_after"]:
            return JSONResponse({"state": "drawing", "done": state["polls"] * 20, "frames": 100}, status_code=202)
        if state["error"]:
            return JSONResponse({"error": {"code": "render_failed", "message": state["error"]}}, status_code=422)
        return Response(CLIP, media_type="video/mp4", headers={"X-Size": "1920x1080", "X-Picture": '""'})
    monkeypatch.setattr(media_tools, "_http", lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://motion"))
    monkeypatch.setattr(media_tools, "COLLECT_EVERY", 0.02)
    monkeypatch.setattr(media_tools, "CLIP_POLL", 0.02)
    return state


def _told(env, setup, seconds, ask="3D motion video yasab ber: ertak"):  # noqa: F811
    seen, script, key, _ = setup
    script += [_reply(calls=[("render_motion_video", {"html": PAGE, "seconds": seconds})]), _reply("Mana.")]
    assert _messages(env, key, ask).status_code == 200
    return seen["bodies"][-1]["messages"][-1]["content"]


def _until(check, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.03)
    return False


def _job(env):
    return env.db.one("SELECT * FROM video_jobs WHERE model='motion' ORDER BY created_at DESC LIMIT 1")


def test_a_short_scene_is_waited_for(env, setup, slow):  # noqa: F811
    told = _told(env, setup, 4)
    assert "motion video is finished" in told and slow["jobs"][0]["later"] == _job(env)["id"]
    assert (_job(env)["status"], _job(env)["size"], _job(env)["cost"]) == ("completed", "1920x1080", 0)


def test_a_story_is_answered_with_its_link_at_once_and_appears_there(env, setup, slow):  # noqa: F811
    slow["ready_after"] = 10 ** 9
    told = _told(env, setup, 20)
    link = re.search(r"\S*/v1/media/\S+", told)[0]
    path = link[link.index("/v1/media/"):]
    assert "is being drawn now" in told and "in about 18 minutes" in told and "Do not say it is finished" in told
    assert _job(env)["status"] == "in_progress"
    page = env.client.get(path, headers={"accept": "text/html,*/*", "accept-language": "uz,ru;q=0.8"})
    assert page.status_code == 202 and "Video tayyorlanmoqda" in page.text and 'http-equiv="refresh"' in page.text
    assert "Видео готовится" in env.client.get(path, headers={"accept": "text/html", "accept-language": "ru-RU,en"}).text
    assert env.client.get(path, headers={"accept": "video/mp4"}).status_code == 409             # a program gets a plain answer
    assert _until(lambda: _job(env)["progress"] >= 95)
    slow["ready_after"] = 0
    assert _until(lambda: _job(env)["status"] == "completed")
    assert env.client.get(path, headers={"accept": "text/html"}).content == CLIP


def test_a_story_that_fails_says_so(env, setup, slow):  # noqa: F811
    slow["error"] = "Rendering took longer than 1700 s."
    assert _told(env, setup, 4).startswith("Error: the video failed: Rendering took longer")
    assert _job(env)["status"] == "failed" and _job(env)["cost"] == 0


def test_a_restart_does_not_lose_a_story(env, setup, slow):  # noqa: F811
    slow["ready_after"] = 10 ** 9
    _told(env, setup, 20)
    job = _job(env)
    assert videos.adopt_renders(env.db, "new-process") == []                  # its process is alive
    env.db.conn().execute("UPDATE video_jobs SET owner='gone' WHERE id=?", (job["id"],))
    videos.recover(env.db)
    assert _job(env)["status"] == "in_progress"                               # not failed: the renderer still draws it
    assert [j["id"] for j in videos.adopt_renders(env.db, "new-process")] == [job["id"]]
    assert _job(env)["owner"] == "new-process"
    env.db.conn().execute("UPDATE video_jobs SET owner='gone', created_at=created_at-7200 WHERE id=?", (job["id"],))
    videos.recover(env.db)
    assert _job(env)["status"] == "failed"                                    # nobody will bring this one


def test_a_story_does_not_take_the_place_of_a_paid_clip(env, setup, slow):  # noqa: F811
    slow["ready_after"] = 10 ** 9
    _told(env, setup, 20)
    row = dict(_job(env))
    env.db.conn().execute("""INSERT INTO video_jobs(id, user_id, key_id, model, public_model, upstream, prompt_chars, status, progress, seconds, size,
        free, price, hold, created_at) VALUES ('video_paid', ?, ?, 'sable-video', 'sable-video', 'flow', 1, 'queued', 0, '8', '1280x720', 1, 0, 0, ?)""",
                          (row["user_id"], row["key_id"], row["created_at"]))
    assert videos.claim(env.db, "me", 1)["id"] == "video_paid"


def test_a_renderer_that_is_gone_ends_the_job(env, setup, slow, monkeypatch):  # noqa: F811
    slow["ready_after"] = 10 ** 9
    _told(env, setup, 20)
    monkeypatch.setattr(media_tools, "LOST_AFTER", 0.1)

    def broken():
        raise httpx.ConnectError("gone")
    monkeypatch.setattr(media_tools, "_http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda request: broken()), base_url="http://motion"))
    assert _until(lambda: _job(env)["status"] == "failed")
    assert asyncio.iscoroutinefunction(media_tools.caretaker)


def test_a_story_that_joined_during_the_look_is_counted_in_the_queue(monkeypatch):
    """Prod, 2026-12-28: two stories asked together were both promised in 12 minutes, though one had to wait for the other."""
    r = _renderer()
    app = {"later": {}, "looks": asyncio.Semaphore(1), "slow": asyncio.Semaphore(1), "waiting": 0}

    async def look(browser, job):
        app["later"]["video_first001"] = {"frames": 100, "done": 30, "state": "drawing"}

    async def nothing(*_):
        return None
    monkeypatch.setattr(r, "look_ahead", look)
    monkeypatch.setattr(r, "_browser", nothing)
    monkeypatch.setattr(r, "_later", nothing)

    class Asked:
        def __init__(self):
            self.app = app

        async def read(self):
            return json.dumps({"html": f'import "{r.STUDIO_URL}studio.js"', "seconds": 2, "fps": 24, "later": "video_second01"}).encode()
    answer = asyncio.run(r.handle_render(Asked()))
    assert answer.status == 202 and json.loads(answer.text) == {"id": "video_second01", "ahead": 70}


def test_every_surface_with_numbers_in_its_shader_has_its_own_program():
    """Prod, 2026-12-28: three.js keeps programs by the text of onBeforeCompile, so the clothes were drawn with the
    old man's hair and looked like straw."""
    for name in ("actors.js", "studio.js"):
        text = (FOLDER / name).read_text()
        for at in [m.start() for m in re.finditer(r"onBeforeCompile = ", text)]:
            body = text[at:text.index("\n    };", at) if "\n    };" in text[at:] else None][:4000]
            written_in = [x for x in re.findall(r"\$\{([a-z_]+)", body) if x in ("scale", "depth", "tint", "sway", "amount", "length", "density", "comb", "thin", "gloss")]
            if written_in:
                assert "customProgramCacheKey" in text[max(0, at - 260):at], (name, written_in)


def test_a_hug_brings_two_people_together():
    plan = ACTORS[ACTORS.index('a.do === "hug" && !four'):]
    assert "whoOf(a.at)" in plan[:60] and "segments.push" in plan[:2000]            # who stands walks up to the other
    assert "steps up to him by itself" in motion_guide.GUIDE


def test_nobody_stands_inside_the_chair_he_sat_on():
    """2026-12-28, owner: the grandfather rose with his legs in the bench. The place of someone seated is the middle of the
    seat; to stand, he comes forward by the length of a thigh, and who walks to a chair stops as far in front of it."""
    plan = ACTORS[ACTORS.index("  function director(who, o)"):ACTORS.index("/** Where he is at second t")]
    assert "who.thigh = four ? 0 : m.l1" in ACTORS
    assert "shifts.push({ from: t0 + 0.3, to: t0 + 0.9, dx, dz })" in plan                      # up and forward
    assert "if (seated && ([\"go\", \"jump\", \"dance\"].includes(a.group)" in plan                # also when he simply walks off
    assert "to = [...to.slice(0, -1), [end[0] + Math.sin(seat.way) * reachOut" in plan          # and in front, before sitting
    assert "const now2 = moved(t, st.before)" in ACTORS                                         # the feet go with the body


def test_a_thing_in_the_hand_is_seen_and_falls_when_let_go():
    """The rose of the same story was never added to the scene, so nobody saw it."""
    hold = ACTORS[ACTORS.index("who.hold = (thing"):]
    assert hold.index("if (!thing.parent) scene.add(thing)") < hold.index("held.push(")
    assert "4.9 * u * u" in hold


def test_a_shot_of_a_place_is_not_taken_for_a_person():
    """An array has `.at` too: a camera pointed at [x, y, z] stopped the whole page."""
    assert "who.filter((w) => w.at && !Array.isArray(w))" in (FOLDER / "studio.js").read_text()


def test_a_story_gives_way_to_a_video_somebody_waits_for():
    """2026-12-28: a 4 s title card took 240 s beside a story, 39 s alone: both drew with every core."""
    render, docker = (FOLDER.parent / "render.py").read_text(), (FOLDER.parent / "Dockerfile").read_text()
    later = render[render.index("async def _later("):]
    assert 'render(await _browser(app, "calm"), job), LATER_TIMEOUT)' in later
    assert later.count('_browser(app, "calm")') == 1                          # and only the story
    assert "exec nice -n 15" in docker and "calm-shell" in docker and 'parent / "calm-shell"' in render


def test_who_sits_is_put_on_the_seat_that_was_built():
    """2026-12-28, live: the model guessed the middle of the bench 30 cm wrong and the grandfather sat on air."""
    kit = (FOLDER / "studio.js").read_text()
    assert "const seatNear = (x, z, high, way)" in kit and "rounded, seatNear }" in kit
    assert ACTORS.count("onSeat(") == 2 and "a.seat = q.high" in ACTORS         # from the start, and after a walk
    start = kit[kit.index("  function start(frame)"):]
    assert start.index("cast.settle()") < start.index("shots(asked)") < start.index("const tick = ")    # once everything is built


def test_the_camera_moves_when_somebody_is_hidden():
    """The same story: a shot of the bench's back, and one of a hug with the child behind the grandfather."""
    kit = (FOLDER / "studio.js").read_text()
    assert "return clearView({ ...s, end, aim" in kit
    view = kit[kit.index("  const clearView = "):kit.index("  const shots = ")]
    assert "if (!d && near2 === 1 && lost < 0.15) return s" in view              # the side that was asked for comes first


def test_two_who_hug_do_not_step_into_each_other():
    assert "back && back.start ? back.start + 0.6 : 0" in ACTORS and "0.14 * Math.abs(a.height - b.height)" in ACTORS and "gap = near2(who, held) +" in ACTORS


def test_whoever_stands_before_the_chair_makes_room():
    """Live, the same day: the grandfather rose through the child, who then hugged him from behind."""
    rise = ACTORS[ACTORS.index("      const rise = (t) =>"):ACTORS.index("      acts.forEach((a, n) => {")]
    assert "c.d.room(who.name" in rise and rise.index("shifts.push(") < rise.index("c.at(free)")        # he has moved before he is asked about
    assert "if (q && Math.hypot(q.x - r.x, q.z - r.z) < 0.03" in ACTORS                                 # or two would ask each other for ever


def test_the_second_copy_of_a_given_thing_is_not_lying_about():
    """A flower that changes hands is often built twice: the other one stood in the path from the first second."""
    assert "if (thing.userData.loose) thing.visible = held.some(" in ACTORS


def test_sitting_that_ends_by_itself_is_a_rise_too():
    """Live: `sit` with `until` and no `stand` was reckoned after everything else, so he rose into the child he hugged."""
    loop = ACTORS[ACTORS.index("      acts.forEach((a, n) => {"):]
    assert loop.index("a.t >= seated.end - 0.5) rise(seated.end - 0.25)") < loop.index('if (a.group === "go")')
    assert "!(b.risen && b.end - 1 <= t)" in ACTORS


def test_two_put_into_each_other_step_apart_before_they_hug():
    assert "else if (d < gap - 0.06) {" in ACTORS and "goal.x + away.x * gap - here.x" in ACTORS


# --- the check before and after drawing (2026-12-28, owner: "kadrma-kadr tekshirsin va fizik jihatdan ham to'g'ri yasalganini tekshirsin")
def _grey(r, k):
    return bytes((x * 7 + y * 5 + k) % 200 for y in range(r.WALK_H) for x in range(r.WALK_W))


def test_every_drawn_frame_is_looked_at():
    r = _renderer()
    black, clip = bytes(r.WALK_W * r.WALK_H), [_grey(r, k // 4) for k in range(96)]
    assert r.walk(clip, 24, True) == ([], "")
    flash = [*clip]
    flash[30], flash[50], flash[51] = black, black, black
    assert r.walk(flash, 24, True)[0] == [(30, 30), (50, 51)]              # one frame, and two
    other = [bytes(255 - v for v in f) for f in clip]
    assert r.walk(clip[:40] + other[40:], 24, True) == ([], "")            # a cut is no flash
    assert "empty for 1.7 s from 1.2 s" in r.walk(clip[:30] + [black] * 40 + clip[70:], 24, True)[1]
    assert r.walk([black] * 12 + clip[12:84] + [black] * 12, 24, True) == ([], "")      # a fade in and out
    assert "stands still" in r.walk(clip[:10] + [clip[10]] * 60, 24, True)[1]
    assert r.walk(clip[:10] + [clip[10]] * 60, 24, False)[1] == ""         # a title card may
    assert r.walk([], 24, True) == ([], "") and r.walk(clip[:1], 24, True) == ([], "")


def test_the_worst_physical_faults_are_told_together():
    r = _renderer()
    assert r.physics(None) == r.physics({"faults": []}) == r.physics({"faults": [None, {"t": 1}]}) == ""
    told = r.physics({"frames": 9, "faults": [{"t": i, "text": f"fault {i}"} for i in range(6)]})
    assert told.startswith("the scene is not physically right: fault 0; fault 1") and "fault 4" not in told and "2 more" in told


def test_a_known_fault_is_drawn_only_on_the_last_try_and_then_told(monkeypatch):
    r = _renderer()

    async def look(browser, job):
        if not job["accept_picture"]:
            raise r.RenderError(422, "bad_picture", "Two people inside each other.", [])
        return "two people inside each other"

    async def draw(browser, job):
        return b"clip", [], "none", "1x1", ""
    monkeypatch.setattr(r, "look_ahead", look)
    monkeypatch.setattr(r, "_draw", draw)
    job = {"html": f'import "{r.STUDIO_URL}studio.js"', "accept_picture": False, "later": None}
    with pytest.raises(r.RenderError):
        asyncio.run(r.render(None, job))
    assert asyncio.run(r.render(None, {**job, "accept_picture": True}))[4] == "two people inside each other"
    assert asyncio.run(r.render(None, {**job, "html": "<p>title</p>"}))[4] == ""

    async def slow(browser, job):
        raise asyncio.TimeoutError
    monkeypatch.setattr(r, "look_ahead", slow)                             # the check never costs the last try its clip
    assert asyncio.run(r.render(None, {**job, "accept_picture": True}))[4] == ""


def test_the_audit_is_part_of_the_kit():
    audit, studio = (FOLDER / "audit.js").read_text(), (FOLDER / "studio.js").read_text()
    assert "window.__studioAudit = (seconds, fps) => audit(" in studio
    for fault in ("inside each other", "sits on nothing", "goes through", "above the ground", "between their hands", "outside the picture"):
        assert fault in audit


def test_who_sits_is_met_from_the_front_and_keeps_his_legs_before_the_seat():
    """Found by the audit in a scene that looked right to the eye: the boy stood inside the bench of the one he ran to."""
    assert "who sits is met from the front, not in his bench" in ACTORS and "seated.side + clamp(" in ACTORS
