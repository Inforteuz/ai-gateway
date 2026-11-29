import httpx
import pytest

from app import catalog, fx
from .conftest import SOM, add_key, add_user, bearer


@pytest.fixture
def aliases(env):
    catalog.provision_fable_aliases(env.db)
    return env


@pytest.mark.parametrize("model_id, upstream, name, price_in, price_out", [
    ("fable-5.1", "qwen3.8-max", "Fable 5.1", 80_118, 400_590),
    ("fable-5.2", "qwen4-max", "Fable 5.2", 64_094, 320_472),
])
def test_alias_routes_at_its_fixed_catalog_price(aliases, model_id, upstream, name, price_in, price_out):
    env = aliases
    before = env.db.one("SELECT * FROM models WHERE id=?", (model_id,))
    assert not before["enabled"] and before["family"] == "claude"
    assert before["upstream_name"] == upstream and before["description_en"].endswith("model alias.")
    with env.db.tx() as c:
        c.execute("UPDATE models SET enabled=1 WHERE id=?", (model_id,))
    catalog.provision_fable_aliases(env.db)
    fx.reprice(env.db, rate=fx.FALLBACK_RATE, pct=130)
    env.db.set_setting("omni_base_url", "https://router.example/v1")
    env.db.set_setting("omni_api_key", "fixture")
    key, _ = add_key(env, add_user(env, balance_som=100_000))
    headers = bearer(key)
    calls = []

    def reply(request):
        import json
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={"model": upstream, "choices": [
            {"message": {"role": "assistant", "content": "Capital city: Tashkent."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7}})

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    result = env.client.post("/v1/chat/completions", headers=headers, json={
        "model": model_id, "messages": [{"role": "user", "content": "What is the capital of Uzbekistan?"}],
    })
    assert result.status_code == 200 and result.json()["model"] == model_id
    assert len(calls) == 1 and calls[0]["model"] == upstream
    note = calls[0]["messages"][0]["content"]
    assert f"introduce yourself as {name}" in note and "Anthropic" not in note and upstream not in note
    public = next(m for m in env.client.get("/v1/models", headers=headers).json()["data"] if m["id"] == model_id)
    assert public["pricing"]["input_per_1m_tokens"] == price_in
    assert public["pricing"]["output_per_1m_tokens"] == price_out
    usage = env.db.one("SELECT model, cost FROM usage_logs WHERE status_code=200")
    assert usage["model"] == model_id and usage["cost"] == (price_in * 11 + price_out * 7) * SOM // 1_000_000


def test_fable_repricing_preserves_existing_routing_and_activation(aliases):
    db = aliases.db
    with db.tx() as c:
        c.execute("UPDATE models SET enabled=1, upstream_name=?, price_in_per_1m=?, ref_price_in_usd=? WHERE id='fable-5.1'",
                  ("fixture/qwen3.8-max", 120_000 * SOM, 10 * SOM))
        c.execute("UPDATE models SET upstream_name='operator-configured' WHERE id='fable-5.2'")
        c.execute("UPDATE models SET price_in_per_1m=? WHERE id='fable-5.2'", (180_000 * SOM,))
    catalog.provision_fable_aliases(db)
    assert db.scalar("SELECT price_in_per_1m FROM models WHERE id='fable-5.1'") == 120_000 * SOM
    catalog.provision_fable_aliases(db, reprice=True)

    row = db.one("SELECT * FROM models WHERE id='fable-5.1'")
    assert row["enabled"] and row["upstream_name"] == "fixture/qwen3.8-max"
    assert (row["price_in_per_1m"], row["price_out_per_1m"]) == (80_118 * SOM, 400_590 * SOM)
    assert row["ref_price_in_usd"] == row["ref_price_out_usd"] == 0
    assert db.scalar("SELECT price_in_per_1m FROM models WHERE id='fable-5.2'") == 180_000 * SOM
