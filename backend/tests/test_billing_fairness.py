"""2026-12-05 audit: a provider's hidden preamble was billed as the client's prompt, and answer ids and
usage fields named the service behind (chatcmpl-kimi-..., cost_in_usd_ticks, usage_evidence)."""
import json

from app.gateway import _answer_id, _prompt_cap, context_tokens, estimate_prompt_tokens
from .conftest import CHAT, add_key, add_model, add_user, bearer

PADDED = {"prompt_tokens": 5266, "completion_tokens": 7, "total_tokens": 5273, "cost_in_usd_ticks": 4031,
          "provider_credits": 2, "usage_evidence": "provider", "estimated": False}
TRACES = ("cost_in_usd_ticks", "provider_credits", "usage_evidence", "estimated")
KIRO_CHAT = {**CHAT, "model": "kiro-row"}


def _kiro(env):
    add_model(env, "kiro-row", upstream="kiro/deepseek-3.2")


def _cap(body):
    return min(estimate_prompt_tokens(body), context_tokens(body))


def test_padded_prompt_count_is_billed_up_to_what_the_client_sent(env):
    env.up["usage"] = PADDED
    _kiro(env)
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/chat/completions", json=KIRO_CHAT, headers=bearer(key))
    assert r.status_code == 200
    usage = r.json()["usage"]
    cap = _cap(KIRO_CHAT)
    assert usage == {"prompt_tokens": cap, "completion_tokens": 7, "total_tokens": cap + 7}
    log = env.db.one("SELECT prompt_tokens, completion_tokens FROM usage_logs WHERE user_id=?", (uid,))
    assert (log["prompt_tokens"], log["completion_tokens"]) == (cap, 7)   # what is shown is what is billed


def test_other_upstreams_are_billed_as_reported(env):
    env.up["usage"] = PADDED     # our own added instructions count there; only kiro/ pads
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/chat/completions", json=CHAT, headers=bearer(key))
    assert r.json()["usage"]["prompt_tokens"] == 5266
    assert env.db.one("SELECT prompt_tokens FROM usage_logs WHERE user_id=?", (uid,))["prompt_tokens"] == 5266


def test_answer_id_and_usage_fields_never_name_the_provider(env):
    env.up["usage"] = PADDED
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/chat/completions", json=CHAT, headers=bearer(key))
    body = r.json()
    assert body["id"] == _answer_id(r.headers["x-request-id"]) and body["id"] != "x"
    assert not any(t in json.dumps(body) for t in TRACES)


def test_stream_ids_and_usage_chunk_are_ours(env):
    env.up["usage"] = PADDED
    _kiro(env)
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    payload = {**KIRO_CHAT, "stream": True, "stream_options": {"include_usage": True}}
    with env.client.stream("POST", "/v1/chat/completions", json=payload, headers=bearer(key)) as r:
        text = "".join(r.iter_text())
        rid = r.headers["x-request-id"]
    chunks = [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:") and "[DONE]" not in line]
    assert chunks and {c.get("id") for c in chunks} == {_answer_id(rid)}
    usage = [c["usage"] for c in chunks if c.get("usage")][-1]
    assert usage["prompt_tokens"] == _cap(payload) and not any(t in text for t in TRACES)
    log = env.db.one("SELECT prompt_tokens FROM usage_logs WHERE user_id=?", (uid,))
    assert log["prompt_tokens"] == usage["prompt_tokens"]


def test_prompt_cache_counters_survive_under_openai_names(env):
    env.up["usage"] = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18,
                       "cache_read_input_tokens": 4, "cache_creation_input_tokens": 3, "cache_creation": {"x": 1}}
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    usage = env.client.post("/v1/chat/completions", json=CHAT, headers=bearer(key)).json()["usage"]
    assert usage["prompt_tokens_details"] == {"cached_tokens": 4, "cache_write_tokens": 3}
    assert "cache_creation" not in usage and "cache_read_input_tokens" not in usage


def test_prompt_cap_rules():
    text = {"messages": [{"role": "user", "content": "Savol " * 200}]}
    est = estimate_prompt_tokens(text)
    assert _prompt_cap({"upstream_name": "qwen3:14b"}, text, "chat/completions", est) is None
    # a padded upstream: the plain 4-characters-a-token count, its preamble is not the client's
    assert _prompt_cap({"upstream_name": "kiro/deepseek-3.2"}, text, "chat/completions", est) == context_tokens(text) < est
    picture = {"messages": [{"role": "user", "content": [{"type": "text", "text": "Bu nima?"},
                                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]}
    assert _prompt_cap({"upstream_name": "kiro/x"}, picture, "chat/completions", 900) is None
    assert _prompt_cap({"upstream_name": "kiro/x"}, text, "images/generations", est) is None


def test_stand_in_hop_keeps_the_same_kind_of_id():
    assert _answer_id("req_0123456789abcdef01234567") == _answer_id("req_0123456789abcdef01234567f")
