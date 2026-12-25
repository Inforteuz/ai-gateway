"""The source behind GPT-5.4 Mini (owner's screenshot 2026-12-26): garbled letters and a lost conversation."""
import json

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from app import one_box

from .conftest import add_key, add_model, add_user, bearer

LINE = "“Salom” — Привет, o‘zbek é 你好 😀 Ё ў"


def garbled(text):
    """As a browser reads UTF-8 bytes in windows-1252."""
    return "".join(bytes([b]).decode("cp1252", "ignore") or chr(b) for b in text.encode())


def test_garbled_text_is_read_again_and_correct_text_is_left_alone():
    assert garbled("“See you tomorrow.”") == "â€œSee you tomorrow.â€\x9d"           # the screenshot
    assert one_box.restore(garbled(LINE)) == LINE
    for fine in (LINE, "plain", "café", "Привет", "naïve “quoted”", "½ £5 ©", ""):
        assert one_box.restore(fine) == fine


@pytest.fixture
def source(env):
    seen, out = [], {"text": LINE}
    ext = FastAPI()

    @ext.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        seen.append(body)
        text = out["text"]
        if not body.get("stream"):
            return {"model": "x", "choices": [{"index": 0, "message": {"role": "assistant", "content": garbled(text)},
                                               "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 5}}

        async def events():
            for piece in [text[i:i + 3] for i in range(0, len(text), 3)]:
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": garbled(piece)}}]}, ensure_ascii=False) + "\n\n"
            yield 'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        return StreamingResponse(events(), media_type="text/event-stream")

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://ext")
    for k, v in {"omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_spill_model": "",
                 "fastpath_enabled": "0"}.items():
        env.db.set_setting(k, v)
    add_model(env, "gpt-mini", upstream="ddgw/gpt-mini", provider="omni")
    add_model(env, "other", upstream="other/gpt", provider="omni")
    key, _ = add_key(env, add_user(env, balance_som=1000))

    def ask(messages, stream=False, model="gpt-mini"):
        r = env.client.post("/v1/chat/completions", headers=bearer(key), json={"model": model, "stream": stream, "messages": messages})
        assert r.status_code == 200, r.text
        if not stream:
            return r.json()["choices"][0]["message"]["content"]
        lines = [json.loads(x[5:]) for x in r.content.decode().splitlines() if x.startswith("data:") and "[DONE]" not in x]
        return "".join((c["delta"].get("content") or "") for x in lines for c in x.get("choices") or [])
    return seen, out, ask


@pytest.mark.parametrize("stream", [False, True])
def test_the_answer_reaches_the_client_whole(source, stream):
    _seen, out, ask = source
    assert ask([{"role": "user", "content": "Salom"}], stream) == LINE
    out["text"] = "Sovuq.\ue200cite\ue2021\ue201 Kiyining."
    assert ask([{"role": "user", "content": "Ob-havo"}], stream) == "Sovuq. Kiyining."


def test_the_conversation_and_the_instructions_go_into_the_one_message(source):
    seen, _out, ask = source
    ask([{"role": "system", "content": "Answer briefly."}, {"role": "user", "content": "Mushugim Zorro."},
         {"role": "assistant", "content": "Yaxshi."}, {"role": "user", "content": [{"type": "text", "text": "Ismi nima?"}]}])
    (message,) = seen[0]["messages"]
    assert message["role"] == "user"
    order = [message["content"].index(x) for x in ("Answer briefly.", "User: Mushugim Zorro.", "Assistant: Yaxshi.", "Ismi nima?")]
    assert order == sorted(order) and message["content"].endswith("Ismi nima?")


def test_the_oldest_turns_are_left_out_of_a_long_conversation():
    turns = [{"role": "user", "content": f"turn {i} " + "x" * 3000} for i in range(9)] + [{"role": "user", "content": "last"}]
    text = one_box.one_message(turns)[0]["content"]
    assert len(text) < one_box.MAX_CHARS + 200 and "turn 8 " in text and "turn 0 " not in text and text.endswith("last")
    assert one_box.one_message([{"role": "user", "content": "hi"}]) == [{"role": "user", "content": "hi"}]


def test_other_sources_are_untouched(source):
    seen, out, ask = source
    out["text"] = "x"
    ask([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}], model="other")
    assert [m["content"] for m in seen[0]["messages"] if m["role"] != "system"] == ["a", "b", "c"]
