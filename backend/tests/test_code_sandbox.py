"""The code sandbox and the line shown while a video is made (2026-12-26, owner's call).

Claude's own sandbox is accepted through the subscription and refuses every run, so a chat model's Python
program runs in ours (docker/sandbox/run.py): no network, one program per container life.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from app import media_tools

from .conftest import add_key, add_user
from .test_media_tools import LINK, MP4, _messages, _offered, _reply, setup  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[2]
ASK = "Menga matematik motion video yasab ber"


@pytest.fixture
def box(env, setup, monkeypatch, tmp_path):  # noqa: F811
    ran, sandbox = [], FastAPI()

    @sandbox.post("/run")
    async def run(request: Request):
        ran.append(await request.json())
        if len(ran) == 1 and "BUSY" in ran[-1]["code"]:
            return JSONResponse({"error": {"code": "busy", "message": "Another program is running."}}, status_code=503)
        if "BROKEN" in ran[-1]["code"]:
            return JSONResponse({"error": {"code": "program_failed", "message": "The program ended with status 1.",
                                           "log": "NameError: name 'np' is not defined"}}, status_code=422)
        return Response(b"text" if "NOTVIDEO" in ran[-1]["code"] else MP4, media_type="video/mp4",
                        headers={"X-Seconds": "6.04", "X-Size": "1280x720"})
    socket = tmp_path / "run.sock"
    socket.touch()
    monkeypatch.setattr(media_tools, "SANDBOX_SOCKET", str(socket))
    monkeypatch.setattr(media_tools, "_sandbox", lambda: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=sandbox), base_url="http://sandbox"))
    monkeypatch.setattr(media_tools, "_RUNS", {})
    seen, script, key, user = setup
    owner, _ = add_key(env, add_user(env, "owner@test.uz", role="admin", balance_som=1000))
    return ran, seen, script, owner, key


def test_the_owners_program_becomes_a_video_with_a_link(env, box):
    ran, seen, script, owner, _ = box
    script += [_reply(calls=[("run_video_code", {"status": "Yasayapman...", "code": "print('BUSY')"})]), _reply("Tayyor.")]
    r = _messages(env, owner, ASK)
    match = LINK.search(r.json()["content"][-1]["text"])
    assert r.status_code == 200 and match and "run_video_code" in _offered(seen["bodies"][0])
    assert [p["code"] for p in ran] == ["print('BUSY')"] * 2            # the first found the sandbox still busy
    job = env.db.one("SELECT model, status, cost, seconds, size FROM video_jobs WHERE id=?", (match[1],))
    assert tuple(job[k] for k in ("model", "status", "cost", "seconds", "size")) == ("motion", "completed", 0, "6", "1280x720")


@pytest.mark.parametrize("code, told", [("BROKEN", "NameError: name 'np'"), ("NOTVIDEO", "not an MP4"), ("", "`code` is empty")])
def test_a_program_that_fails_goes_back_with_its_output(env, box, code, told):
    _, seen, script, owner, _ = box
    script += [_reply(calls=[("run_video_code", {"code": code})]), _reply("Bo'lmadi.")]
    assert _messages(env, owner, ASK).status_code == 200
    assert told in seen["bodies"][1]["messages"][-1]["content"]


@pytest.mark.parametrize("who, owner_gets, others_get", [("owner", True, False), ("all", True, True), ("0", False, False)])
def test_who_may_run_code(env, box, who, owner_gets, others_get):
    _, seen, script, owner, other = box
    env.db.set_setting("chat_code_sandbox", who)
    for key, gets in ((owner, owner_gets), (other, others_get)):
        script.append(_reply("Qanday video?"))
        _messages(env, key, ASK)
        assert ("run_video_code" in _offered(seen["bodies"][-1])) is gets


def test_a_busy_sandbox_is_not_waited_for_without_end(env, box, monkeypatch):
    ran, seen, script, owner, _ = box

    class Taken:
        async def acquire(self):
            await media_tools.asyncio.sleep(30)

        def release(self):
            raise AssertionError("released a lock it never had")
    monkeypatch.setattr(media_tools, "_ONE_PROGRAM", Taken())
    monkeypatch.setattr(media_tools, "CODE_QUEUE_WAIT", 0.05)
    script += [_reply(calls=[("run_video_code", {"code": "print(1)"})]), _reply("Bo'lmadi.")]
    _messages(env, owner, ASK)
    assert "busy" in seen["bodies"][1]["messages"][-1]["content"] and ran == []


def test_failed_programs_count_too(env, box, monkeypatch):
    ran, seen, script, owner, other = box
    env.db.set_setting("chat_code_sandbox", "all")
    monkeypatch.setattr(media_tools, "MAX_RUNS_AN_HOUR", 1)
    for n, key in enumerate((owner, owner, other)):
        script += [_reply(calls=[("run_video_code", {"code": f"BROKEN {n}"})]), _reply("Bo'lmadi.")]
        _messages(env, key, f"{ASK} {n}")
    told = [b["messages"][-1]["content"] for b in seen["bodies"][1::2]]
    assert ["most allowed" in t for t in told] == [False, True, False] and len(ran) == 2


def test_an_endless_answer_is_cut(env, box, monkeypatch):
    _, seen, script, owner, _ = box
    monkeypatch.setattr(media_tools, "MAX_CLIP_BYTES", 100)
    script += [_reply(calls=[("run_video_code", {"code": "print(1)"})]), _reply("Bo'lmadi.")]
    _messages(env, owner, ASK)
    assert "usable size" in seen["bodies"][1]["messages"][-1]["content"]


def test_a_call_from_an_account_without_the_tool_runs_nothing(env, box):
    ran, _, script, _, other = box
    script += [_reply(calls=[("run_video_code", {"code": "print(1)"})]), _reply("ok")]
    _messages(env, other, ASK)
    assert ran == []


def test_no_socket_no_tool(env, box, monkeypatch):
    _, seen, script, owner, _ = box
    monkeypatch.setattr(media_tools, "SANDBOX_SOCKET", "/nowhere/run.sock")
    script.append(_reply("Qanday video?"))
    _messages(env, owner, ASK)
    assert "run_video_code" not in _offered(seen["bodies"][0])


# --- the line while waiting ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("ask, language", [
    ("Birorta motion video tayyorlab ber menga 3D multiplikatsion video rolik bo'lsin", "uz"), ("video yasa", "uz"),
    ("Менга қисқа видео ясаб бер", "uz-cyrl"), ("Сделай короткий ролик про кофе", "ru"), ("make a video of waves", "en"), ("", "en")])
def test_our_own_line_is_in_the_language_of_the_chat(ask, language):
    said = {media_tools.status_line({}, ask) for _ in range(80)}
    assert said <= set(media_tools.PROGRESS[language]) and len(said) > 1


def test_the_models_line_is_used_unless_it_is_unfit():
    assert media_tools.status_line({"status": " Robot  haqida\nmultfilm "}, "x") == "Robot haqida multfilm"
    for unfit in ("", None, 5, "x" * 300, "see https://a.b"):
        assert media_tools.status_line({"status": unfit}, "make a clip") in media_tools.PROGRESS["en"]


def test_every_slow_tool_asks_for_the_line():
    tools = media_tools.functions({"video": True, "motion": True, "code": "all", "image": True}, {})
    asked = {t["function"]["name"] for t in tools if "status" in t["function"]["parameters"].get("required", [])}
    assert asked == media_tools.SLOW


# --- the sandbox itself -------------------------------------------------------------------------------------------
@pytest.fixture
def server():
    folder = pathlib.Path(tempfile.mkdtemp(prefix="sb", dir="/tmp"))        # a socket's path must be short
    (folder / "s").mkdir()
    (folder / "s" / "left-behind").write_text("x")
    (folder / "s" / "run.sock" / "deep").mkdir(parents=True)        # a program can put a folder in its place
    (folder / "s" / "run.sock" / "deep").chmod(0)
    fake = folder / "bin"
    fake.mkdir()
    (fake / "ffprobe").write_text('#!/bin/sh\necho \'{"streams":[{"width":640,"height":360}],"format":{"duration":"2.5"}}\'\n')
    (fake / "ffprobe").chmod(0o755)
    env = {**os.environ, "SANDBOX_SOCKET": str(folder / "s" / "run.sock"), "SANDBOX_WORK": str(folder / "job"),
           "SECRET_OF_THE_SERVER": "1", "PATH": f"{fake}:{os.environ['PATH']}"}
    proc = subprocess.Popen([sys.executable, str(ROOT / "docker/sandbox/run.py")], env=env)
    end = time.time() + 10
    while not (folder / "s" / "run.sock").is_socket() and time.time() < end:
        time.sleep(0.05)
    yield proc, folder
    proc.kill()
    proc.wait()
    shutil.rmtree(folder, ignore_errors=True)


def _run(folder, code, timeout=20):
    with httpx.Client(transport=httpx.HTTPTransport(uds=str(folder / "s" / "run.sock")), timeout=30) as c:
        return c.post("http://sandbox/run", json={"code": code, "timeout": timeout})


@pytest.mark.parametrize("code, status, want", [
    ("open('output.mp4','wb').write(b'clip')", 200, None),
    ("import os;os.makedirs('media/partial_movie_files');open('media/partial_movie_files/a.mp4','wb').write(b'x');"
     "open('media/b.mp4','wb').write(b'clip')", 200, None),
    ("import os;print(sorted(k for k in os.environ if 'SECRET' in k));raise SystemExit(3)", 422, "program_failed"),
    ("print('hi')", 422, "no_video"),
    ("import time;time.sleep(60)", 422, "timeout")])
def test_one_program_and_then_the_sandbox_ends(server, code, status, want):
    proc, folder = server
    assert not (folder / "s" / "left-behind").exists()
    r = _run(folder, code, 5)
    assert r.status_code == status, r.text
    if want:
        err = r.json()["error"]
        assert err["code"] == want and ("[]" in err["log"] or want != "program_failed")
    else:
        assert r.content == b"clip" and r.headers["x-size"] == "640x360" and r.headers["x-seconds"] == "2.50"
    assert proc.wait(5) == 0


def test_the_sandbox_has_no_network_and_nothing_to_steal():
    compose = (ROOT / "docker-compose.motion.yml").read_text()
    ours = compose[compose.index("\n  sandbox:"):compose.index("\nvolumes:")]
    for line in ("network_mode: none", "read_only: true", 'cap_drop: ["ALL"]', "no-new-privileges:true", "pids_limit", "mem_limit"):
        assert line in ours
    assert "environment" not in ours and ours.count("sandbox_socket:/run/sandbox") == 1 and "docker.sock" not in ours
