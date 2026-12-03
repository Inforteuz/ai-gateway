from concurrent.futures import ThreadPoolExecutor
import uuid

from app import request_receipts
from app.common import ApiError

from .conftest import add_key, bearer
from .test_protocols import CLAUDE_BODY, TOOL_REPLY, _sse_chunks, _upstream


def test_completed_request_keeps_one_charge_and_private_receipt(env):
    calls, key = _upstream(env, reply=TOOL_REPLY)
    headers = {**bearer(key), "Idempotency-Key": "review-op"}
    first = env.client.post("/v1/messages", headers=headers, json=CLAUDE_BODY)
    retry = env.client.post("/v1/messages", headers=headers, json=CLAUDE_BODY)
    assert first.status_code == 200 and retry.status_code == 409
    assert retry.headers["Location"] == first.headers["Location"]
    assert retry.headers["X-Request-Id"] == first.headers["X-Request-Id"]
    assert len(calls) == 1
    assert env.db.scalar("SELECT COUNT(*) FROM usage_logs") == 1
    receipt = env.client.get(first.headers["Location"], headers=bearer(key)).json()
    assert receipt["state"] == "succeeded" and receipt["prompt_tokens"] == 50
    other, _ = add_key(env, env.db.scalar("SELECT id FROM users"))
    assert env.client.get(first.headers["Location"], headers=bearer(other)).status_code == 404
    conflict = env.client.post("/v1/messages", headers=headers, json={**CLAUDE_BODY, "max_tokens": 40})
    assert conflict.status_code == 409 and "Location" not in conflict.headers
    assert len(calls) == 1


def test_stream_receipt_reaches_terminal_state(env):
    calls, key = _upstream(env, stream=_sse_chunks({"content": "Complete."}))
    response = env.client.post("/v1/messages", headers={**bearer(key), "Idempotency-Key": "stream-op"},
                               json={**CLAUDE_BODY, "stream": True})
    assert response.status_code == 200 and "message_stop" in response.text and len(calls) == 1
    result = env.client.get(response.headers["Location"], headers=bearer(key)).json()
    assert result["state"] == "succeeded" and result["completion_tokens"] == 30


def test_concurrent_operation_claims_have_one_owner(env):
    _upstream(env, reply=TOOL_REPLY)
    key_id = env.db.scalar("SELECT id FROM api_keys")

    def make_claim(_):
        candidate = "req_" + uuid.uuid4().hex[:24]
        try:
            request_receipts.claim(env.db, key_id=key_id, operation_key="one-operation",
                                   endpoint="chat/completions", raw=b"same document", request_id=candidate,
                                   owner=env.app.state.instance_id)
            return candidate
        except ApiError as exc:
            assert exc.code == "duplicate_request"
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        winners = [result for result in pool.map(make_claim, range(6)) if result]
    assert len(winners) == 1
    assert request_receipts.receipt(env.db, key_id, winners[0])["state"] == "in_progress"


def test_browser_preflight_permits_operation_and_session_headers(env):
    import httpx

    origin = str(httpx.URL(scheme="http", host="fixture"))
    r = env.client.options("/v1/chat/completions", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "Idempotency-Key, X-SF-Session",
    })
    assert r.status_code == 200
    assert "idempotency-key" in r.headers["Access-Control-Allow-Headers"].lower()


def test_cache_benchmark_lanes_measure_receipts_through_the_gateway(env):
    import json
    import re

    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import StreamingResponse

    from .test_agent_cache_bench import bench

    _, key = _upstream(env)
    env.db.conn().execute("UPDATE api_keys SET rpm_limit=500")
    env.db.set_setting("ip_rpm", "500")
    env.client.headers.update(bearer(key))
    upstream = FastAPI()
    lane = {"cache": False}

    @upstream.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        messages = body["messages"]
        last = messages[-1]
        if last["role"] == "tool":
            chunks = _sse_chunks({"content": last["content"]})
        elif body.get("tools"):
            chunks = _sse_chunks({"tool_calls": [{"index": 0, "id": "fixture_call", "type": "function",
                                 "function": {"name": "read_fixture", "arguments": '{"index":16}'}}]},
                                 finish="tool_calls")
        else:
            chunks = _sse_chunks({"content": re.search(r"CASE-[0-9]+", last["content"]).group()})
        chunks[-2] = "data: " + json.dumps({
            "choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30,
            "prompt_tokens_details": {"cached_tokens": 80 if lane["cache"] and len(messages) > 2 else 0}},
        }) + "\n\n"

        async def events():
            for chunk in chunks:
                yield chunk

        return StreamingResponse(events(), media_type="text/event-stream")

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream))
    base = str(env.client.base_url) + "/v1"
    for cache_enabled in (False, True):
        lane["cache"] = cache_enabled
        for client_name in bench.WIRES:
            rows = bench.conversation(env.client, base, client_name, "agent-model", receipts=True)
            assert len(rows) == 17 and all(r["correct"] and r["cost_micro_som"] > 0 for r in rows)
            assert rows[0]["cache_read_tokens"] == 0
            assert all(r["cache_read_tokens"] == (80 if cache_enabled else 0) for r in rows[1:])
            assert all(r["input_tokens"] == 120 for r in rows)
