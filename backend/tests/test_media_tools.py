"""Chat models make videos through tools the gateway runs (app/media_tools.py, 2026-12-17).

Claude Desktop and Codex users asked a Smartface model for a motion video and got "I can't":
the vendors' own apps make one with server tools (Claude's code sandbox, OpenAI's hosted tools)
that the gateway dropped. Now, when the user asks for a video or an animation, the model is
offered generate_video (the video model, billed as /v1/videos) and render_motion_video (an HTML
animation recorded by the motion renderer, free); the gateway runs them and hands back a link
that opens without an API key.
"""
import base64
import json
import re

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from app import media_tools

from .conftest import SOM, add_key, add_model, add_user, bearer

MP4 = b"\x00\x00\x00\x18ftypmp42" + bytes(range(200))
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
LINK = re.compile(r"(?:https?://\S+)?/v1/media/(video_[0-9a-f]{24})\.mp4\?e=\d+&s=[0-9a-f]{32}")


def _reply(content=None, calls=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"call_{i}", "type": "function",
                              "function": {"name": name, "arguments": json.dumps(args)}}
                             for i, (name, args) in enumerate(calls)]
    return {"id": "x", "object": "chat.completion", "model": "m",
            "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10}}


@pytest.fixture
def setup(env, monkeypatch):
    seen = {"bodies": [], "renders": [], "clips": []}
    script = []
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        seen["bodies"].append(await request.json())
        return script.pop(0)

    renderer = FastAPI()

    @renderer.post("/render")
    async def render(request: Request):
        body = await request.json()
        seen["renders"].append(body)
        if "BROKEN" in body["html"]:
            return JSONResponse({"error": {"code": "page_load_failed", "message": "The page did not load",
                                           "console": ["ReferenceError: gsap is not defined"]}}, status_code=422)
        return Response(MP4, media_type="video/mp4", headers={"X-Console-Errors": "[]"})

    cluster = FastAPI()

    @cluster.post("/v1/videos/generations")
    async def clip(request: Request):
        seen["clips"].append(await request.json())
        return {"model": "flow", "data": [{"b64_mp4": base64.b64encode(MP4).decode(), "mime_type": "video/mp4",
                                           "seconds": 8, "size": "720x1280"}]}

    @cluster.post("/v1/images/generations")
    async def picture(request: Request):
        seen.setdefault("pictures", []).append(await request.json())
        return {"created": 1, "data": [{"b64_json": base64.b64encode(PNG).decode()}]}

    monkeypatch.setattr(media_tools, "_http", lambda: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=renderer), base_url="http://motion"))
    monkeypatch.setattr(media_tools, "CLIP_POLL", 0.05)
    monkeypatch.setattr(media_tools, "_MADE", {})
    monkeypatch.setattr(media_tools, "_renderer_rests_until", 0.0)
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cluster), base_url="http://cluster")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_spill_model": "",
                 "fastpath_enabled": "0", "motion_base_url": "http://motion", "cluster_base_url": "http://cluster/v1",
                 "cluster_api_key": "cluster-token"}.items():
        env.db.set_setting(k, v)
    add_model(env, "claude-x", upstream="claude-x", provider="omni")
    add_model(env, "sable-video", upstream="flow", provider="cluster", price_in=0, price_out=5_000 * SOM)
    add_model(env, "sable-image-pro", upstream="image-pro", provider="cluster", price_in=0, price_out=500 * SOM)
    user = add_user(env, balance_som=100_000)
    key, _ = add_key(env, user)
    return seen, script, key, user


def _messages(env, key, text, stream=False, tools=None):
    return env.client.post("/v1/messages", headers=bearer(key), json={
        "model": "claude-x", "max_tokens": 900, "stream": stream, **({"tools": tools} if tools else {}),
        "messages": [{"role": "user", "content": text}]})


def _offered(body):
    return [t["function"]["name"] for t in body.get("tools") or []]


def test_claude_desktop_gets_a_motion_video_with_a_link_that_opens_without_a_key(env, setup):
    seen, script, key, user = setup
    script += [_reply("Yasayapman.", calls=[("render_motion_video", {"html": "<html><body>Hi</body></html>",
                                                                    "seconds": 3, "aspect_ratio": "9:16"})]),
               _reply("Tayyor! Videoni yuqoridagi havoladan oching.")]
    r = _messages(env, key, "Menga logotip uchun 3 soniyalik motion video yasab ber")
    assert r.status_code == 200, r.text
    answer = r.json()
    text = "".join(b.get("text", "") for b in answer["content"] if b["type"] == "text")
    assert answer["stop_reason"] == "end_turn"
    assert not any(b["type"] == "tool_use" for b in answer["content"])
    match = LINK.search(text)
    assert match, text                                   # the link the model left out is added to its answer
    first, second = seen["bodies"]
    assert {"generate_video", "render_motion_video"} <= set(_offered(first))
    assert seen["renders"] == [{"html": "<html><body>Hi</body></html>", "seconds": 3.0, "fps": 30,
                                "width": 720, "height": 1280}]
    tool_msg = second["messages"][-1]
    assert tool_msg["role"] == "tool" and match[1] in tool_msg["content"]
    # The clip is kept as a free job of this user, and its link opens in a browser: no key
    job = env.db.one("SELECT model, status, cost, free, size FROM video_jobs WHERE id=?", (match[1],))
    assert (job["model"], job["status"], job["cost"], job["size"]) == ("motion", "completed", 0, "720x1280")
    path = match[0][match[0].index("/v1/media/"):]
    got = env.client.get(path)
    assert got.status_code == 200 and got.content == MP4 and got.headers["content-type"] == "video/mp4"
    part = env.client.get(path, headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and part.content == MP4[:10]
    assert part.headers["content-range"] == f"bytes 0-9/{len(MP4)}"
    assert env.client.get(path.replace("&s=", "&s=0")).status_code == 404       # a changed signature opens nothing
    assert env.client.get(path.split("?")[0]).status_code == 404


def test_a_page_that_fails_goes_back_to_the_model_with_its_errors(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("render_motion_video", {"html": "BROKEN"})]),
               _reply(calls=[("render_motion_video", {"html": "<p>fixed</p>"})]),
               _reply("Mana video.")]
    r = _messages(env, key, "Animatsiya qilib ber")
    assert r.status_code == 200, r.text
    second = seen["bodies"][1]
    assert "gsap is not defined" in second["messages"][-1]["content"]
    assert LINK.search(r.json()["content"][-1]["text"])
    assert len(seen["renders"]) == 2


def test_an_ai_clip_is_queued_billed_as_one_clip_and_linked(env, setup):
    seen, script, key, user = setup
    script += [_reply(calls=[("generate_video", {"prompt": "A drone shot over Samarkand at sunrise",
                                                 "aspect_ratio": "9:16"})]),
               _reply("Video tayyor.")]
    before = env.db.scalar("SELECT balance FROM wallets WHERE user_id=?", (user,))
    r = _messages(env, key, "Samarqand haqida video generatsiya qil")
    assert r.status_code == 200, r.text
    match = LINK.search(r.json()["content"][-1]["text"])
    assert match
    assert seen["clips"][0]["prompt"] == "A drone shot over Samarkand at sunrise"
    assert seen["clips"][0]["size"] == "720x1280"
    job = env.db.one("SELECT model, status, cost FROM video_jobs WHERE id=?", (match[1],))
    assert (job["model"], job["status"]) == ("sable-video", "completed") and job["cost"] == 5_000 * SOM
    after = env.db.scalar("SELECT balance FROM wallets WHERE user_id=?", (user,))
    assert before - after >= 5_000 * SOM
    assert env.client.get(match[0][match[0].index("/v1/media/"):]).content == MP4


def test_no_video_tools_when_the_user_did_not_ask_for_a_video(env, setup):
    seen, script, key, _user = setup
    script += [_reply("Salom!")]
    r = _messages(env, key, "Salom, qalaysan?")
    assert r.status_code == 200, r.text
    assert not set(_offered(seen["bodies"][0])) & media_tools.NAMES


def test_the_owner_can_turn_the_tools_off(env, setup):
    seen, script, key, _user = setup
    env.db.set_setting("chat_media_tools", "0")
    script += [_reply("Video qila olmayman.")]
    assert _messages(env, key, "video yasa").status_code == 200
    assert not set(_offered(seen["bodies"][0])) & media_tools.NAMES


def test_without_a_renderer_only_the_clip_tool_is_offered(env, setup):
    seen, script, key, _user = setup
    env.db.set_setting("motion_base_url", "")
    script += [_reply("ok")]
    assert _messages(env, key, "video kerak").status_code == 200
    assert _offered(seen["bodies"][0]) == ["generate_video"]


def test_client_tools_still_reach_the_client_after_a_render(env, setup):
    seen, script, key, _user = setup
    bash = {"name": "Bash", "description": "Run a command", "input_schema": {"type": "object", "properties": {
        "command": {"type": "string"}}}}
    script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>"})]),
               _reply("Saqlayman.", calls=[("Bash", {"command": "curl -o intro.mp4 LINK"})])]
    r = _messages(env, key, "intro uchun motion video yasab, papkaga saqla", tools=[bash])
    assert r.status_code == 200, r.text
    answer = r.json()
    assert answer["stop_reason"] == "tool_use"
    uses = [b for b in answer["content"] if b["type"] == "tool_use"]
    assert [u["name"] for u in uses] == ["Bash"]
    assert _offered(seen["bodies"][0])[0] == "Bash"


def test_claude_streaming_gets_the_answer_as_events(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>"})]), _reply("Tayyor.")]
    with env.client.stream("POST", "/v1/messages", headers=bearer(key), json={
            "model": "claude-x", "max_tokens": 900, "stream": True,
            "messages": [{"role": "user", "content": "motion video yasa"}]}) as r:
        assert r.status_code == 200
        raw = r.read().decode()
    assert "event: message_start" in raw and "event: message_stop" in raw
    assert LINK.search(raw.replace("\\u0026", "&"))


def test_codex_gets_the_video_through_the_responses_api(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>"})]), _reply("Video tayyor.")]
    body = {"model": "claude-x", "stream": True, "input": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Make a motion video intro"}]}],
        "tools": [{"type": "function", "name": "shell", "parameters": {"type": "object", "properties": {}}},
                  {"type": "image_generation"}]}
    with env.client.stream("POST", "/v1/responses", headers=bearer(key), json=body) as r:
        assert r.status_code == 200
        raw = r.read().decode()
    assert "response.completed" in raw
    done = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ")]
    final = [e for e in done if e.get("type") == "response.completed"][0]["response"]
    text = final["output"][0]["content"][0]["text"]
    assert LINK.search(text)
    assert {"render_motion_video", "shell"} <= set(_offered(seen["bodies"][0]))


def test_codex_without_streaming(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>"})]), _reply("Done.")]
    r = env.client.post("/v1/responses", headers=bearer(key), json={"model": "claude-x", "input": "animate my logo"})
    assert r.status_code == 200, r.text
    out = r.json()["output"]
    assert LINK.search(out[0]["content"][0]["text"])


def test_asked_for_reads_the_last_user_turns_only():
    chat = lambda *turns: {"messages": [{"role": r, "content": t} for r, t in turns]}  # noqa: E731
    assert media_tools.asked_for(chat(("user", "Menga VIDEO kerak")))
    assert media_tools.asked_for(chat(("user", "Сделай видеоролик"), ("assistant", "ok"), ("user", "ha")))
    assert media_tools.asked_for(chat(("user", [{"type": "input_text", "text": "animatsiya qil"}])))
    assert not media_tools.asked_for(chat(("user", "kod yoz")))
    old = [("user", "video yasa"), ("assistant", "ok")] + [("user", f"keyingi {i}") for i in range(2)]
    assert not media_tools.asked_for(chat(*old))


def test_code_that_mentions_video_or_animation_is_not_an_ask():
    """An offered tool turns a streamed answer into one put together first: a coding session that
    only mentions these words must keep its stream (review 2026-12-17)."""
    chat = lambda text: {"messages": [{"role": "user", "content": text}]}  # noqa: E731
    for text in ("fix the video player bug in VideoPlayer.tsx", "The CSS animation is janky, why?",
                 "```css\n.a { animation: spin 1s }\n```\nbuni tuzat", "Video upload endpoint returns 500, debug it",
                 "<system-reminder>video yasa</system-reminder>\nkod yoz"):
        assert not media_tools.asked_for(chat(text)), text
    for text in ("fix the image upload component", "the icon is misaligned", "rasm yuklash ishlamayapti"):
        assert not media_tools.asked_for(chat(text), media_tools.IMAGE_INTENT), text
    for text in ("Create a 10 second promo clip", "Mahsulotim uchun reklama video tayyorla", "нужно видео для инстаграма"):
        assert media_tools.asked_for(chat(text)), text


def test_a_turn_with_the_clients_own_call_goes_back_to_the_client(env, setup):
    seen, script, key, _user = setup
    bash = {"name": "Bash", "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}}}
    script += [_reply("Avval papkani ko'raman.", calls=[("Bash", {"command": "ls"}),
                                                        ("render_motion_video", {"html": "<p>x</p>"})])]
    r = _messages(env, key, "motion video yasab papkaga saqla", tools=[bash])
    assert r.status_code == 200, r.text
    uses = [b for b in r.json()["content"] if b["type"] == "tool_use"]
    assert [u["name"] for u in uses] == ["Bash"] and r.json()["stop_reason"] == "tool_use"
    assert seen["renders"] == [] and len(seen["bodies"]) == 1


def test_a_client_function_with_the_same_name_stays_the_clients(env, setup):
    seen, script, key, _user = setup
    own = {"name": "generate_video", "input_schema": {"type": "object", "properties": {"prompt": {"type": "string"}}}}
    script += [_reply(calls=[("generate_video", {"prompt": "sea"})])]
    r = _messages(env, key, "video yasa: dengiz", tools=[own])
    assert r.status_code == 200, r.text
    assert [b["name"] for b in r.json()["content"] if b["type"] == "tool_use"] == ["generate_video"]
    assert _offered(seen["bodies"][0]).count("generate_video") == 1 and seen["clips"] == []


def test_a_forced_search_names_web_search_when_clip_tools_are_offered(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("web_search", {"query": "x"})]), _reply("ok")]
    from cluster import web_search

    async def fake(options):
        return "[Web search results]\nx", []
    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(web_search, "search", fake)
    try:
        r = env.client.post("/v1/messages", headers=bearer(key), json={
            "model": "claude-x", "max_tokens": 300,
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 2}],
            "messages": [{"role": "user", "content": "Search the web, then make a video about today's news"}]})
    finally:
        mp.undo()
    assert r.status_code == 200, r.text
    first = seen["bodies"][0]
    if "tool_choice" in first:
        assert first["tool_choice"] in ("required", {"type": "function", "function": {"name": "web_search"}})
        if "generate_video" in _offered(first):
            assert first["tool_choice"] == {"type": "function", "function": {"name": "web_search"}}


def test_the_same_clip_asked_again_is_not_made_or_billed_twice(env, setup):
    """A client that timed out sends the same conversation again: it gets the clip it paid for."""
    seen, script, key, user = setup
    for _ in range(2):
        script += [_reply(calls=[("generate_video", {"prompt": "A red balloon over Tashkent"})]), _reply("Tayyor.")]
    first = _messages(env, key, "video yasa: shar")
    second = _messages(env, key, "video yasa: shar")
    assert first.status_code == second.status_code == 200
    assert LINK.search(first.json()["content"][-1]["text"])[1] == LINK.search(second.json()["content"][-1]["text"])[1]
    assert len(seen["clips"]) == 1
    assert env.db.scalar("SELECT COUNT(*) FROM video_jobs WHERE user_id=? AND model='sable-video'", (user,)) == 1


def test_motion_videos_per_hour_are_limited(env, setup):
    seen, script, key, _user = setup
    env.db.set_setting("motion_hourly_limit", "1")
    script += [_reply(calls=[("render_motion_video", {"html": "<p>1</p>"})]),
               _reply(calls=[("render_motion_video", {"html": "<p>2</p>"})]), _reply("ok")]
    assert _messages(env, key, "motion video yasa").status_code == 200
    assert len(seen["renders"]) == 1
    assert "most allowed" in seen["bodies"][2]["messages"][-1]["content"]


def _codex(text, stream):
    return {"model": "claude-x", "stream": stream, "input": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}],
        "tools": [{"type": "function", "name": "shell", "parameters": {"type": "object", "properties": {}}},
                  {"type": "image_generation", "output_format": "png"}]}


def test_codex_draws_a_picture_and_gets_openais_image_item(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("generate_image", {"prompt": "A blue fox logo", "size": "1024x1024"})]),
               _reply("Mana logotip.")]
    r = env.client.post("/v1/responses", headers=bearer(key), json=_codex("Draw me a logo with a blue fox", False))
    assert r.status_code == 200, r.text
    out = r.json()["output"]
    assert out[0]["type"] == "image_generation_call" and out[0]["status"] == "completed"
    assert base64.b64decode(out[0]["result"]) == PNG
    assert out[1]["type"] == "message" and out[1]["content"][0]["text"] == "Mana logotip."
    assert seen["pictures"][0]["prompt"] == "A blue fox logo"
    assert "generate_image" in _offered(seen["bodies"][0])
    assert "generate_video" not in _offered(seen["bodies"][0])     # a picture was asked for, not a video
    assert env.db.scalar("SELECT COUNT(*) FROM usage_logs WHERE model='sable-image-pro' AND status_code=200") == 1


def test_codex_streaming_shows_the_picture_item_before_the_text(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("generate_image", {"prompt": "fox"})]), _reply("Tayyor.")]
    with env.client.stream("POST", "/v1/responses", headers=bearer(key), json=_codex("rasm chizib ber: tulki", True)) as r:
        assert r.status_code == 200
        raw = r.read().decode()
    events = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ")]
    done = [e["item"]["type"] for e in events if e.get("type") == "response.output_item.done"]
    assert done == ["image_generation_call", "message"]
    final = [e for e in events if e.get("type") == "response.completed"][0]["response"]
    assert [o["type"] for o in final["output"]] == ["image_generation_call", "message"]


def test_no_picture_tool_without_codexs_hosted_tool(env, setup):
    seen, script, key, _user = setup
    script += [_reply("ok")]
    r = env.client.post("/v1/responses", headers=bearer(key), json={"model": "claude-x", "input": "rasm chizib ber"})
    assert r.status_code == 200, r.text
    assert not set(_offered(seen["bodies"][0])) & media_tools.NAMES


def test_a_clip_that_takes_long_still_gets_its_link_which_says_not_ready_yet(env, setup, monkeypatch):
    seen, script, key, _user = setup
    env.db.set_setting("video_max_concurrent", "0")          # the queue only fills: the clip never starts
    monkeypatch.setattr(media_tools, "CLIP_WAIT", 0.3)
    script += [_reply(calls=[("generate_video", {"prompt": "waves"})]), _reply("Biroz kuting.")]
    r = _messages(env, key, "video yasa: to'lqinlar")
    assert r.status_code == 200, r.text
    match = LINK.search(r.json()["content"][-1]["text"])
    assert match
    assert "still being made" in seen["bodies"][1]["messages"][-1]["content"]
    early = env.client.get(match[0][match[0].index("/v1/media/"):])
    assert early.status_code == 409 and early.json()["error"]["code"] == "video_not_ready"


def test_codex_stream_keeps_sending_events_while_the_clip_is_made(env, setup, monkeypatch):
    from app import gateway
    seen, script, key, _user = setup
    monkeypatch.setattr(gateway, "SEARCH_PING_EVERY", 0.05)
    monkeypatch.setattr(media_tools, "CLIP_POLL", 0.3)
    script += [_reply(calls=[("generate_video", {"prompt": "waves"})]), _reply("Done.")]
    body = _codex("make a video of waves", True)
    with env.client.stream("POST", "/v1/responses", headers=bearer(key), json=body) as r:
        raw = r.read().decode()
    kinds = [json.loads(line[6:])["type"] for line in raw.splitlines() if line.startswith("data: ")]
    assert kinds.count("response.in_progress") >= 3 and kinds[-1] == "response.completed"


def _sse_events(raw: str) -> list[tuple[str, dict]]:
    out, kind = [], None
    for line in raw.splitlines():
        if line.startswith("event: "):
            kind = line[7:]
        elif line.startswith("data: "):
            data = json.loads(line[6:])
            out.append((kind or data.get("type"), data))
    return out


def test_claude_stream_says_what_it_is_doing_while_the_clip_is_made(env, setup, monkeypatch):
    # Claude Desktop showed only "Thinking" for minutes while the clip was made (2026-12-17): a plain line
    # is a text block of its own, sent while the clip is still being made. The model writes it (2026-12-26).
    from app import gateway
    seen, script, key, _user = setup
    monkeypatch.setattr(gateway, "SEARCH_PING_EVERY", 0.05)
    monkeypatch.setattr(media_tools, "CLIP_POLL", 0.3)
    script += [_reply(calls=[("generate_video", {"prompt": "waves", "status": "To'lqinlar  videosini\nyasayapman, 2-3 daqiqa..."})]),
               _reply("Tayyor.")]
    with env.client.stream("POST", "/v1/messages", headers=bearer(key), json={
            "model": "claude-x", "max_tokens": 900, "stream": True,
            "messages": [{"role": "user", "content": "video yasa: to'lqinlar"}]}) as r:
        assert r.status_code == 200
        raw = r.read().decode()
    events = _sse_events(raw)
    kinds = [k for k, _ in events]
    starts = [d for k, d in events if k == "content_block_start"]
    assert [d["index"] for d in starts] == list(range(len(starts)))     # the answer's blocks follow the line
    first = [d for k, d in events if k == "content_block_delta" and d["index"] == 0][0]["delta"]["text"]
    assert first == "To'lqinlar videosini yasayapman, 2-3 daqiqa...\n\n"
    assert "ping" in kinds[kinds.index("content_block_start"):]       # it came while the clip was still being made
    assert LINK.search(raw.replace("\\u0026", "&"))
    assert kinds[-1] == "message_stop"


def test_no_progress_line_when_no_slow_tool_runs(env, setup):
    seen, script, key, _user = setup
    script += [_reply("Qanday video kerak?")]
    with env.client.stream("POST", "/v1/messages", headers=bearer(key), json={
            "model": "claude-x", "max_tokens": 900, "stream": True,
            "messages": [{"role": "user", "content": "motion video yasay olasanmi?"}]}) as r:
        raw = r.read().decode()
    texts = [d["delta"]["text"] for k, d in _sse_events(raw) if k == "content_block_delta"]
    assert texts == ["Qanday video kerak?"]


def test_codex_stream_starts_the_answer_with_the_line_while_rendering(env, setup, monkeypatch):
    from app import gateway
    seen, script, key, _user = setup
    monkeypatch.setattr(gateway, "SEARCH_PING_EVERY", 0.05)
    monkeypatch.setattr(media_tools, "CLIP_POLL", 0.3)
    script += [_reply(calls=[("generate_video", {"prompt": "waves"})]), _reply("Done.")]
    with env.client.stream("POST", "/v1/responses", headers=bearer(key), json=_codex("make a video of waves", True)) as r:
        raw = r.read().decode()
    events = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ")]
    kinds = [e["type"] for e in events]
    first_delta = kinds.index("response.output_text.delta")
    said = events[first_delta]["delta"]                                # the model left its own line out
    assert said.removesuffix("\n\n") in media_tools.PROGRESS["en"]
    assert "response.in_progress" in kinds[first_delta:]              # sent while the clip was still being made
    final = [e for e in events if e["type"] == "response.completed"][0]["response"]
    assert len(final["output"]) == 1                                   # one message: the line, then the answer
    text = final["output"][0]["content"][0]["text"]
    assert text.startswith(said) and LINK.search(text)


def test_the_longest_render_allowed_fits_in_both_timeouts():
    # A 20 s glass-and-blur page took 190 s for 600 frames on the server (2026-12-17): the 900
    # frames the renderer allows need about 285 s, more than its old 240 s. The gateway waits
    # longer than the renderer, so the model gets the renderer's own error, not a cut connection.
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[2] / "docker" / "motion" / "render.py").read_text()
    const = lambda name: float(re.search(rf"^{name} = ([\d_.]+)", src, re.M)[1].replace("_", ""))   # noqa: E731
    slow_fps = 600 / 190
    assert const("MAX_FRAMES") / slow_fps < const("RENDER_TIMEOUT") < media_tools.RENDER_TIMEOUT
    assert media_tools.RENDER_TIMEOUT < 600 - 120          # SDKs give up at 600 s; two model turns fit beside it


def test_client_tool_names_are_logged_once_without_the_conversation(caplog):
    # How a clip can be shown inside Claude Desktop depends on its own file tools: their names are
    # logged (once per set), never their descriptions or the messages
    media_tools._SEEN.clear()
    body = {"tools": [{"name": "Bash", "description": "secret-ish text", "input_schema": {}},
                      {"type": "function", "function": {"name": "present_files"}}],
            "messages": [{"role": "user", "content": "private words"}]}
    with caplog.at_level("INFO", logger=media_tools.log.name):
        media_tools.note_client_tools(body, "anthropic")
        media_tools.note_client_tools(body, "anthropic")
    lines = [r.getMessage() for r in caplog.records if "client tools" in r.getMessage()]
    assert lines == ["client tools (anthropic, 2): Bash, present_files"]
    assert "private" not in caplog.text and "secret" not in caplog.text


def test_an_agent_loop_cannot_make_the_same_video_again_and_again(env, setup):
    # Claude Desktop rendered one ask five times (2026-12-17): it planned to "render and check", could
    # not watch the clip, and its own tool calls between gave each render a fresh request
    seen, script, key, _user = setup
    ask = "motion video yasab ber: shisha kub"
    loop = [{"role": "user", "content": ask},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "tu_1", "name": "TodoWrite", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"}]}]
    answers = []
    for messages in ([loop[0]], loop, loop):
        script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>"})]), _reply("Tayyor.")]
        r = env.client.post("/v1/messages", headers=bearer(key), json={
            "model": "claude-x", "max_tokens": 900, "messages": messages,
            "tools": [{"name": "TodoWrite", "input_schema": {"type": "object"}}]})
        assert r.status_code == 200, r.text
        answers.append(r.json()["content"][-1]["text"])
    assert len(seen["renders"]) == 2
    told = seen["bodies"][-1]["messages"][-1]["content"]
    assert told.startswith("Error: 2 videos were already made") and "Do not make another one" in told
    assert LINK.search(answers[-1])[0] in told                       # the user still gets the latest link
    assert "do not make it again" in seen["bodies"][1]["messages"][-1]["content"]


def test_a_new_ask_may_make_a_new_video(env, setup):
    seen, script, key, _user = setup
    for ask in ("motion video yasa: kub", "motion video yasa: kub", "endi motion video yasa: shar"):
        script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>"})]), _reply("Tayyor.")]
        assert _messages(env, key, ask).status_code == 200
    assert len(seen["renders"]) == 3


def test_an_unreachable_renderer_is_tried_once_and_then_not_offered(env, setup, monkeypatch):
    # 2026-12-25: the API had lost the renderer's network. The model was told to "try again in a minute",
    # so Codex wrote the page three times in one ask and showed the "Rendering" line each time
    seen, script, key, _user = setup
    tried = []

    def refuse(request):
        tried.append(request.url.path)
        raise httpx.ConnectError("[Errno -2] Name or service not known")

    working = media_tools._http
    monkeypatch.setattr(media_tools, "_http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>"})]), _reply("Hozir yasab bo'lmadi.")]
    r = _messages(env, key, "Birorta motion video yasab ber")
    assert r.status_code == 200 and "Hozir yasab bo'lmadi." in r.json()["content"][-1]["text"], r.text
    told = seen["bodies"][1]["messages"][-1]["content"]
    assert told.startswith("Error: the motion renderer is not available") and "Do not call this tool again" in told
    assert "render_motion_video" not in _offered(seen["bodies"][1])          # not even on the next turn
    script += [_reply("Hozircha yo'q.")]                                     # nor on the agent's next request
    assert _messages(env, key, "Birorta motion video yasab ber").status_code == 200
    assert "render_motion_video" not in _offered(seen["bodies"][2])
    assert len(tried) == 1

    monkeypatch.setattr(media_tools, "_http", working)                       # back, and the rest is over
    monkeypatch.setattr(media_tools, "_renderer_rests_until", 0.0)
    script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>"})]), _reply("Tayyor.")]
    assert LINK.search(_messages(env, key, "Birorta motion video yasab ber").json()["content"][-1]["text"])


# --- /v1/chat/completions (2026-12-28): a bot asked there for a video, no tool was offered, and the model made up
# a link to videos.example.com -------------------------------------------------------------------------------------
def _chat_body(text, **more):
    return {"model": "claude-x", "messages": [{"role": "user", "content": text}], **more}


def _chat_chunks(raw: str) -> list[dict]:
    return [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]


def test_chat_completions_gets_the_video_too(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("render_motion_video", {"html": "<p>x</p>", "aspect_ratio": "9:16"})]), _reply("Tayyor.")]
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json=_chat_body("9:16 motion video yasab ber"))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["object"] == "chat.completion" and data["choices"][0]["finish_reason"] == "stop"
    assert LINK.search(data["choices"][0]["message"]["content"])
    assert not data["choices"][0]["message"].get("tool_calls")
    assert data["usage"] == {"prompt_tokens": 200, "completion_tokens": 20, "total_tokens": 220}     # both turns
    assert {"generate_video", "render_motion_video"} <= set(_offered(seen["bodies"][0]))
    assert seen["bodies"][0]["max_tokens"] > 4096           # a page is longer than the default answer


def test_chat_completions_streams_the_line_then_the_answer(env, setup, monkeypatch):
    from app import gateway
    seen, script, key, _user = setup
    monkeypatch.setattr(gateway, "SEARCH_PING_EVERY", 0.05)
    monkeypatch.setattr(media_tools, "CLIP_POLL", 0.3)
    script += [_reply(calls=[("generate_video", {"prompt": "waves", "status": "Making the waves..."})]), _reply("Done.")]
    body = _chat_body("make a video of waves", stream=True, stream_options={"include_usage": True})
    with env.client.stream("POST", "/v1/chat/completions", headers=bearer(key), json=body) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        raw = r.read().decode()
    chunks = _chat_chunks(raw)
    deltas = [c["choices"][0]["delta"] for c in chunks if c["choices"]]
    text = "".join(d.get("content") or "" for d in deltas)
    assert text.startswith("Making the waves...\n\n") and "Done." in text and LINK.search(text)
    assert [d["role"] for d in deltas if "role" in d] == ["assistant"]
    assert ": keepalive" in raw[raw.index("Making the waves"):]          # sent while the clip was being made
    assert len({c["id"] for c in chunks}) == 1 and {c["model"] for c in chunks} == {"claude-x"}
    assert chunks[-1]["choices"] == [] and chunks[-1]["usage"]["total_tokens"] == 220
    assert raw.rstrip().endswith("data: [DONE]")


def test_an_ordinary_chat_goes_the_ordinary_way(env, setup):
    seen, script, key, _user = setup
    for more, text in (({}, "Salom, qalaysan?"), ({"response_format": {"type": "json_object"}}, "video yasa, JSON qaytar"),
                       ({"functions": [{"name": "f", "parameters": {}}]}, "make a video")):
        script += [_reply("Salom.")]
        r = env.client.post("/v1/chat/completions", headers=bearer(key), json=_chat_body(text, **more))
        assert r.status_code == 200, r.text
        assert _offered(seen["bodies"][-1]) == [] and r.json()["choices"][0]["message"]["content"] == "Salom."
    assert len(seen["bodies"]) == 3
    assert env.client.post("/v1/chat/completions", headers=bearer(key), content=b"{not json").status_code == 400
    assert env.client.post("/v1/chat/completions", json=_chat_body("make a video")).status_code == 401


def test_chat_client_calls_still_go_back_to_the_client(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("send_message", {"text": "hi"})])]
    tool = {"type": "function", "function": {"name": "send_message", "parameters": {"type": "object", "properties": {}}}}
    with env.client.stream("POST", "/v1/chat/completions", headers=bearer(key),
                           json=_chat_body("make a video and send it", stream=True, tools=[tool])) as r:
        chunks = _chat_chunks(r.read().decode())
    calls = [c["choices"][0]["delta"]["tool_calls"] for c in chunks if c["choices"][0]["delta"].get("tool_calls")]
    assert calls[0][0]["function"]["name"] == "send_message" and calls[0][0]["index"] == 0
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert {"send_message", "render_motion_video"} <= set(_offered(seen["bodies"][0]))


def test_a_chat_stream_that_cannot_start_is_an_http_error(env, setup):
    _seen, _script, key, _user = setup
    body = {**_chat_body("make a video", stream=True), "model": "no-such-model"}
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json=body)
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"


def test_the_same_chat_operation_does_not_make_two_clips(env, setup):
    seen, script, key, _user = setup
    script += [_reply(calls=[("generate_video", {"prompt": "waves"})]), _reply("Done."),
               _reply(calls=[("generate_video", {"prompt": "waves, again"})]), _reply("Done.")]
    headers = {**bearer(key), "Idempotency-Key": "op-video-0001"}
    first = env.client.post("/v1/chat/completions", headers=headers, json=_chat_body("make a video of waves"))
    again = env.client.post("/v1/chat/completions", headers=headers, json=_chat_body("make a video of waves"))
    assert first.status_code == 200 and "Location" in first.headers
    assert again.status_code == 409 and len(seen["clips"]) == 1
