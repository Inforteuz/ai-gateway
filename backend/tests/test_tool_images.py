"""Pictures inside tool results reach a model that can see (2026-12-21: Opus 5 could not see screenshots)."""
import json

import httpx
import pytest
from fastapi import FastAPI, Request

from app import gateway, protocols, tool_images
from .conftest import add_key, add_model, add_user, bearer
from .test_channels import chain_to

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
URL = "data:image/png;base64," + PNG


def shot(tool_id="toolu_1", data=PNG, text="Screenshot taken", **extra):
    content = [{"type": "text", "text": text}] if text else []
    return {"type": "tool_result", "tool_use_id": tool_id, **extra, "content": content + [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}]}


def body(*results, model="claude-opus-5", **extra):
    return {"model": model, "max_tokens": 50, "messages": [
        {"role": "user", "content": "Look at the page"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {}}]},
        {"role": "user", "content": list(results or [shot()])}], **extra}


def pictures(message):
    return [p["image_url"]["url"] for p in message["content"] if p["type"] == "image_url"]


def test_translation_keeps_the_picture_of_a_tool_result():
    tool = protocols.anthropic_to_chat(body())["messages"][-1]
    assert tool["role"] == "tool" and tool["content"][0]["text"] == "Screenshot taken" and pictures(tool) == [URL]
    plain = protocols.anthropic_to_chat(body({"type": "tool_result", "tool_use_id": "toolu_1", "content": [
        {"type": "text", "text": "done"}]}))["messages"][-1]
    assert plain["content"] == "done"


def test_translation_keeps_the_picture_of_a_codex_tool_result():
    chat, _ = protocols.responses_to_chat({"model": "gpt-6-sol", "input": [
        {"type": "function_call", "call_id": "c1", "name": "view_image", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": [{"type": "input_image", "image_url": URL}]}]})
    assert chat["messages"][-1]["role"] == "tool" and pictures(chat["messages"][-1]) == [URL]


def test_the_cache_mark_stays_on_the_tool_result():
    chat = protocols.anthropic_to_chat(body(shot(cache_control={"type": "ephemeral"})), cache_hints=True)
    placed = tool_images.place(chat["messages"], True)
    assert placed[-2]["content"][0]["cache_control"] and pictures(placed[-1]) == [URL]


def test_a_picture_follows_all_results_of_the_turn_and_joins_the_users_words():
    chat = protocols.anthropic_to_chat(body(shot("toolu_1"), {"type": "tool_result", "tool_use_id": "toolu_2", "content": "ok"},
                                            {"type": "text", "text": "and now?"}))
    before = json.dumps(chat)
    placed = tool_images.place(chat["messages"], True)
    assert [m["role"] for m in placed] == ["user", "assistant", "tool", "tool", "user"]
    assert placed[2]["content"] == "Screenshot taken" and pictures(placed[4]) == [URL]
    assert "toolu_1" in placed[4]["content"][0]["text"] and placed[4]["content"][-1]["text"] == "and now?"
    assert json.dumps(chat) == before


def test_a_model_without_vision_gets_a_note():
    placed = tool_images.place(protocols.anthropic_to_chat(body())["messages"], False)
    assert [m["role"] for m in placed] == ["user", "assistant", "tool"]
    assert placed[-1]["content"] == "Screenshot taken\n" + tool_images.BLIND


@pytest.mark.parametrize("total,kept", [(20, 20), (21, 11), (30, 20), (31, 11)])
def test_old_pictures_are_dropped_in_steps(total, kept):
    chat = protocols.anthropic_to_chat(body(*[shot(f"t{i}", data=f"{i:04d}") for i in range(total)]))
    placed = tool_images.place(chat["messages"], True)
    assert len(pictures(placed[-1])) == kept and pictures(placed[-1])[-1].endswith(f"{total - 1:04d}")
    assert sum(tool_images.OLD in str(m["content"]) for m in placed) == total - kept


def test_a_tool_picture_is_counted_but_is_not_the_users_attachment():
    chat = protocols.anthropic_to_chat(body())
    assert tool_images.count(chat) == 1 and not gateway.has_images(chat) and gateway.count_attachments(chat) == 0
    chat["messages"][-1]["content"].pop()
    assert gateway.estimate_prompt_tokens(protocols.anthropic_to_chat(body())) > gateway.estimate_prompt_tokens(chat) + 700


def _omni(env, *, broken=()):
    seen = []
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        sent = await request.json()
        seen.append(sent)
        if sent["model"] in broken:
            from fastapi.responses import JSONResponse
            return JSONResponse({"error": {"message": "down"}}, status_code=502)
        return {"choices": [{"index": 0, "message": {"role": "assistant", "content": "I see it"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3}}

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    env.db.set_setting("omni_base_url", "http://front-tunnel:20128/v1")
    env.db.set_setting("omni_api_key", "omni-key")
    return seen


def _ask(env, sent):
    key, _ = add_key(env, add_user(env, balance_som=100_000))
    return env.client.post("/v1/messages", json=sent, headers=bearer(key))


def test_claude_receives_the_screenshot(env):
    seen = _omni(env)
    add_model(env, "claude-opus-5", upstream="claude/claude-opus-5", provider="omni")
    r = _ask(env, body())
    assert r.status_code == 200, r.text
    assert pictures(seen[-1]["messages"][-1]) == [URL]


def test_a_large_screenshot_is_not_refused(env):
    seen = _omni(env)
    add_model(env, "claude-opus-5", upstream="claude/claude-opus-5", provider="omni")
    big = "A" * (env.app.state.config.max_body_bytes + 1000)
    assert _ask(env, body(shot(data=big))).status_code == 200 and len(seen) == 1


def test_a_stand_in_without_vision_still_answers(env):
    """A user's own picture stops at a blind stand-in; a tool's picture must not break the session."""
    seen = _omni(env, broken=("claude/claude-opus-5",))
    add_model(env, "claude-opus-5", upstream="claude/claude-opus-5", provider="omni")
    add_model(env, "blind-zaxira", upstream="mmweb/MiniMax-M3.1-Flash", provider="omni", listed=0)
    chain_to(env, "claude-opus-5", "blind-zaxira")
    r = _ask(env, body())
    assert r.status_code == 200, r.text
    assert seen[-1]["model"] == "mmweb/MiniMax-M3.1-Flash" and tool_images.BLIND in seen[-1]["messages"][-1]["content"]


def test_a_tools_picture_link_must_be_public(env):
    seen = _omni(env)
    add_model(env, "claude-opus-5", upstream="claude/claude-opus-5", provider="omni")
    inside = {"type": "tool_result", "tool_use_id": "toolu_1", "content": [
        {"type": "image", "source": {"type": "url", "url": "http://127.0.0.1:8310/secret.png"}}]}
    assert _ask(env, body(inside)).status_code == 400 and not seen
