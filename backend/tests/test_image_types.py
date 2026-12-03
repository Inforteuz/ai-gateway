"""A picture's data URI is labelled by its bytes (2026-12-03): WebP sent as image/jpeg was
rejected by one provider 36 times in three minutes."""
import base64

from app import image_types as it
from .conftest import add_key, add_model, add_user, bearer, configure_external

WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 24
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 24


def uri(mime, data):
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def test_the_label_follows_the_bytes():
    assert it.fix_data_uri(uri("image/jpeg", WEBP)) == uri("image/webp", WEBP)
    assert it.fix_data_uri(uri("image/png", JPEG)) == uri("image/jpeg", JPEG)
    right = uri("image/png", PNG)
    assert it.fix_data_uri(right) is right                              # already right: untouched
    odd = uri("image/png", b"not a picture at all, just bytes")
    assert it.fix_data_uri(odd) is odd                                  # unknown bytes: left alone
    assert it.fix_data_uri("https://example.com/a.jpg") == "https://example.com/a.jpg"


def test_messages_are_copied_only_where_a_label_changed():
    msgs = [{"role": "user", "content": [{"type": "text", "text": "what is this?"},
                                         {"type": "image_url", "image_url": {"url": uri("image/jpeg", WEBP)}}]},
            {"role": "assistant", "content": "a cat"}]
    out = it.fix_messages(msgs)
    assert out[0]["content"][1]["image_url"]["url"].startswith("data:image/webp;base64,")
    assert msgs[0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;")   # the body is not modified
    assert out[1] is msgs[1]
    fine = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": uri("image/png", PNG)}}]}]
    assert it.fix_messages(fine) is fine


def test_the_provider_gets_the_real_label(env):
    configure_external(env)
    add_model(env, "vision-x", upstream="vision-up", provider="external")
    key, _ = add_key(env, add_user(env, balance_som=5000))
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json={"model": "vision-x", "messages": [
        {"role": "user", "content": [{"type": "text", "text": "Describe"},
                                     {"type": "image_url", "image_url": {"url": uri("image/jpeg", WEBP)}}]}]})
    assert r.status_code == 200, r.text
    url = env.ext["last"]["messages"][-1]["content"][-1]["image_url"]["url"]
    assert url.startswith("data:image/webp;base64,")
