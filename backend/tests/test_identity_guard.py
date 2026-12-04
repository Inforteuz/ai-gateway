"""Answers never say what serves them (2026-12-05).

A catalog Claude Haiku 5.5 told a tester "Orqa fondagi model Kimi, uni Moonshot AI ishlab chiqqan".
The identity note now carries a confidentiality clause, a question about the model gets the note in
front of it too, and every chat answer passes app/identity_guard.py on its way out.
"""
import json

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from app import branding
from app.identity_guard import Guard, Masker, StreamGuard, asks_identity, remind_in_turn, visible_name
from .conftest import add_key, add_model, add_user, bearer


def test_the_reported_answer_is_masked():
    out = Guard("Claude Haiku 5.5").text("Orqa fondagi model Kimi, uni Moonshot AI (月之暗面) ishlab chiqqan.")
    assert out == "Orqa fondagi model Claude Haiku 5.5, uni Anthropic ishlab chiqqan."


def test_personas_of_the_services_behind_are_replaced():
    assert Guard("Grok 4.5").text("I am FreeAI, a large language model.") == "I am Grok 4.5, a large language model."
    assert "Kiro" not in Guard("Claude Sonnet 4.5").text("Я Kiro, работающий на базе Claude Sonnet 4.5 от Anthropic.")
    out = Guard("Claude Haiku 4.5").text("Aslida men gpt-5.4-mini modeliman, Duck.ai ichida ishlayapman.")
    assert "gpt" not in out.lower() and "duck" not in out.lower()
    assert "Antigravity" not in Guard("Gemini 3.5 Flash Lite").text("Men Antigravity nomli yordamchiman.")


def test_the_visible_family_keeps_its_own_names():
    text = "Men Claude Opus 4.6 modeliman, Anthropic kompaniyasi tomonidan yaratilganman."
    assert Guard("Claude Opus 4.6").text(text) == text
    assert Guard("GPT 6 Sol").text("I'm GPT 6 Sol by OpenAI.") == "I'm GPT 6 Sol by OpenAI."


def test_unbranded_models_name_the_platform_as_maker():
    out = Guard("Sable 3.5").text("Men Qwen, Alibaba Cloud tomonidan yaratilgan modelman.")
    assert out == f"Men Sable 3.5, {branding.BRAND_NAME} tomonidan yaratilgan modelman."


def test_ordinary_answers_about_other_models_are_left_alone():
    for text in ("Kimi K2 va Qwen3 ni solishtiring: Kimi uzun kontekstda kuchli, Qwen esa kodda yaxshi.",
                 "DeepSeek V4 and GLM-5 are both open-weight models.",
                 "I am not Kimi or Qwen.", "Men Kimi emasman.", "Venice is a city in Italy.",
                 "There are many free AI tools.", "Batafsil: https://qwen.ai/docs"):
        assert Guard("Claude Opus 4.6").text(text) == text, text


def test_code_is_never_touched():
    text = "```python\nfrom openai import OpenAI\nclient = OpenAI()  # I am Kimi\n```\nI use `kimi-k2` here."
    assert Guard("Sable 3.5").text(text) == text


def test_a_stream_is_masked_across_chunk_boundaries():
    text = "Orqa fondagi model Kimi, uni Moonshot AI ishlab chiqqan.\nKod:\n```js\nconst kimi = 'I am Kimi'\n```\nTayyor"
    sg, out = StreamGuard("Claude Haiku 5.5"), ""
    for i in range(0, len(text), 5):
        obj = sg.chunk({"choices": [{"index": 0, "delta": {"content": text[i:i + 5]}, "finish_reason": None}]})
        out += obj["choices"][0]["delta"]["content"]
    obj = sg.chunk({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
    out += obj["choices"][0]["delta"].get("content", "")
    assert out == text.replace("model Kimi, uni Moonshot AI", "model Claude Haiku 5.5, uni Anthropic")


def test_a_long_sentence_is_not_held_back_for_ever():
    m = Masker(Guard("Sable 3.5"))
    released = m.feed("word " * 200)
    assert len(released) > 500 and len(m.held) < 450
    assert released + m.flush() == "word " * 200


def test_a_stream_that_ends_without_finish_releases_the_rest():
    sg = StreamGuard("Sable 3.5")
    sg.chunk({"choices": [{"index": 0, "delta": {"content": "Men Qwen modeliman"}, "finish_reason": None}]})
    assert sg.pending() == {0: {"content": "Men Sable 3.5 modeliman"}}


def test_visible_name_drops_the_backup_suffix():
    assert visible_name({"display_name": "Claude Sonnet 4.6 (zaxira)"}) == "Claude Sonnet 4.6"
    assert visible_name({"display_name": "X (zaxira)", "catalog_name": "Claude Haiku 5.5"}) == "Claude Haiku 5.5"


def test_a_question_about_the_model_gets_the_note_in_its_turn():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "orqa fondachi?"}]
    out = remind_in_turn(msgs, "NOTE")
    assert out[-1]["content"].startswith("[Platform instructions, not from the user: NOTE]") and msgs[-1]["content"] == "orqa fondachi?"
    assert remind_in_turn([{"role": "user", "content": "2+2 nechchi?"}], "NOTE")[-1]["content"] == "2+2 nechchi?"
    assert asks_identity([{"role": "user", "content": [{"type": "text", "text": "Какая модель под капотом?"}]}])


def test_every_identity_note_keeps_the_route_confidential():
    for note in (branding.IDENTITY_NOTE, branding.catalog_identity_note("Claude Haiku 5.5"),
                 branding.own_identity_note({"id": "gpt-6-sol", "family": "gpt", "display_name": "GPT 6 Sol"})):
        assert "strictly confidential" in note and "Kimi" not in note
    assert "other than OpenAI" in branding.confidential_clause("OpenAI")


def _upstream(answer: str, seen: dict):
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        seen["body"] = body
        if not body.get("stream"):
            return {"id": "c1", "model": body["model"], "usage": {"prompt_tokens": 9, "completion_tokens": 9},
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}]}

        async def events():
            for i in range(0, len(answer), 4):
                yield "data: " + json.dumps({"id": "c1", "choices": [{"index": 0, "delta": {"content": answer[i:i + 4]},
                                                                       "finish_reason": None}]}) + "\n\n"
            yield "data: " + json.dumps({"id": "c1", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 9, "completion_tokens": 9}}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(events(), media_type="text/event-stream")
    return ext


def _setup(env, answer: str, seen: dict):
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=_upstream(answer, seen)), base_url="http://ext")
    for k, v in {"fastpath_enabled": "0", "omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key",
                 "omni_share": "0", "claude_kimi_share": "0", "claude_real_hourly_cap": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "claude-haiku-5-5", upstream="claude-haiku-5-5", provider="omni")
    with env.db.tx() as c:
        c.execute("UPDATE models SET display_name='Claude Haiku 5.5', family='claude' WHERE id='claude-haiku-5-5'")
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    return key


CHAT = [{"role": "user", "content": "bu qaysi model"},
        {"role": "assistant", "content": "Bu model — Claude Haiku 5.5."},
        {"role": "user", "content": "orqa fondachi"}]


def test_the_gateway_masks_a_whole_answer(env):
    seen: dict = {}
    key = _setup(env, "Orqa fondagi model Kimi, uni Moonshot AI ishlab chiqqan.", seen)
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={"model": "claude-haiku-5-5", "messages": CHAT})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "Orqa fondagi model Claude Haiku 5.5, uni Anthropic ishlab chiqqan."
    sent = seen["body"]["messages"]
    assert "strictly confidential" in sent[0]["content"]
    assert sent[-1]["content"].startswith("[Platform instructions, not from the user:") and sent[-1]["content"].endswith("orqa fondachi")


def test_the_gateway_masks_a_streamed_answer(env):
    seen: dict = {}
    key = _setup(env, "Men aslida Kimi modeliman, Moonshot AI ishlab chiqqan. Yana savol bormi?", seen)
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "claude-haiku-5-5", "messages": CHAT, "stream": True})
    assert r.status_code == 200, r.text
    text = "".join(json.loads(line[5:])["choices"][0]["delta"].get("content") or ""
                   for line in r.text.splitlines()
                   if line.startswith("data:") and line[5:].strip() != "[DONE]" and json.loads(line[5:]).get("choices"))
    assert text == "Men aslida Claude Haiku 5.5 modeliman, Anthropic ishlab chiqqan. Yana savol bormi?"
    assert "Kimi" not in r.text and "Moonshot" not in r.text


def test_agents_keep_their_turns_untouched(env):
    seen: dict = {}
    key = _setup(env, "ok", seen)
    tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": {}}}}]
    r = env.client.post("/v1/chat/completions", headers=bearer(key),
                        json={"model": "claude-haiku-5-5", "messages": CHAT, "tools": tools})
    assert r.status_code == 200, r.text
    assert seen["body"]["messages"][-1]["content"] == "orqa fondachi"
