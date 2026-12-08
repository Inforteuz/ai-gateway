"""The prompt rewrite for Image Pro / video never hands a chat reply to the generator (2026-12-08).

With the pool's keys spent, a Gemini web account answered the rewrite like a consumer chat ("I can try
to find an image like that for you, but can't create...") and that sentence went to the image model.
"""
import asyncio

import pytest

from app import prompt_boost as pb

SETTINGS = {"pool_base_url": "http://pool/v1", "pool_api_key": "k"}


@pytest.mark.parametrize("text", [
    "I can try to find an image like that for you, but can't create one right now.",
    "Sorry, I can't help with making pictures of that.",
    "Here's a prompt: a goat smiling in a meadow, photorealistic",
    "Unfortunately I am unable to generate images, but here is a description of a goat.",
    "A goat in a field. Note: I cannot create images myself.",
])
def test_chat_replies_are_not_prompts(text):
    assert not pb._usable(text)


def test_a_real_prompt_is_kept():
    assert pb._usable("A smiling goat standing in a sunlit alpine meadow, photorealistic, 85mm lens, "
                      "shallow depth of field, soft morning light, fine fur texture.")


def _run(env, monkeypatch, replies):
    seen = []

    async def fake_ask(client, url, headers, body, timeout):
        seen.append(body)
        return replies.pop(0) if replies else ""
    monkeypatch.setattr(pb, "_ask", fake_ask)
    out = asyncio.run(pb.enhance(env.app.state, SETTINGS, "kulib turgan echki", pb.IMAGE_SYSTEM))
    return out, seen


def test_the_instruction_rides_in_the_user_turn_for_the_pool(env, monkeypatch):
    out, seen = _run(env, monkeypatch, ["A smiling goat on a green hill at golden hour, photorealistic, 50mm, fine fur detail."])
    assert out.startswith("A smiling goat")
    msgs = seen[0]["messages"]
    assert [m["role"] for m in msgs] == ["user"]                    # a web account drops system messages
    assert msgs[0]["content"].startswith(pb.IMAGE_SYSTEM) and msgs[0]["content"].endswith("kulib turgan echki")


def test_a_chat_reply_falls_back_to_the_users_own_words(env, monkeypatch):
    out, seen = _run(env, monkeypatch, ["I can try to find an image like that for you, but can't create one.",
                                        "Sorry, I can't make pictures."])
    assert len(seen) == 2                                             # both pool models were asked
    assert out.startswith("kulib turgan echki") and "I can" not in out
