import json

import httpx
import pytest

from app import catalog
from .conftest import SOM, add_key, add_user, bearer


@pytest.mark.parametrize("model_id, variant, name, price_in, price_out", [
    ("fable-5.1", "Qwen3.8-Max", "Fable 5.1", 80_118, 400_590),
    ("fable-5.2", "Qwen4-Max", "Fable 5.2", 64_094, 320_472),
])
def test_alias_pins_the_exact_qwen_variant_and_prices(env, model_id, variant, name, price_in, price_out):
    assert catalog.forced_variant(model_id) == variant
    catalog.provision_fable_aliases(env.db, enable=True)
    row = env.db.one("SELECT * FROM models WHERE id=?", (model_id,))
    assert row["provider"] == "cluster" and row["upstream_name"] == "qwen" and row["enabled"]
    assert row["family"] == "claude" and row["description_en"].endswith("model alias.")

    env.db.set_setting("cluster_base_url", "http://cluster/v1")
    key, _ = add_key(env, add_user(env, balance_som=100_000))
    calls = []

    def reply(request):
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={"model": variant, "choices": [
            {"message": {"role": "assistant", "content": "Capital city: Tashkent."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7}})

    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    result = env.client.post("/v1/chat/completions", headers=bearer(key), json={
        "model": model_id, "messages": [{"role": "user", "content": "What is the capital of Uzbekistan?"}],
    })
    assert result.status_code == 200 and result.json()["model"] == model_id
    assert len(calls) == 1
    sent = calls[0]
    assert sent["model"] == "qwen" and sent["sf_force_variant"] == variant
    assert sent["sf_catalog_name"] == name and sent["sf_allow_fallback"] is False
    assert sent["sf_public_model"] == model_id
    public = next(m for m in env.client.get("/v1/models", headers=bearer(key)).json()["data"] if m["id"] == model_id)
    assert public["pricing"]["input_per_1m_tokens"] == price_in
    assert public["pricing"]["output_per_1m_tokens"] == price_out
    usage = env.db.one("SELECT model, cost, attribution FROM usage_logs WHERE status_code=200")
    assert usage["model"] == model_id
    assert usage["cost"] == (price_in * 11 + price_out * 7) * SOM // 1_000_000
    meta = json.loads(usage["attribution"])
    assert meta["route_model"] == model_id and meta["provider"] == "cluster"


def test_aliases_start_disabled_until_explicitly_enabled(env):
    catalog.provision_fable_aliases(env.db)
    assert env.db.scalar("SELECT COUNT(*) FROM models WHERE id LIKE 'fable-%' AND enabled=0") == 2
    catalog.provision_fable_aliases(env.db, enable=True)
    assert env.db.scalar("SELECT COUNT(*) FROM models WHERE id LIKE 'fable-%' AND enabled=1") == 2


def test_fable_repricing_updates_prices_without_reenabling(env):
    catalog.provision_fable_aliases(env.db, enable=True)
    with env.db.tx() as c:
        c.execute("UPDATE models SET price_in_per_1m=? WHERE id='fable-5.1'", (120_000 * SOM,))
    catalog.provision_fable_aliases(env.db, reprice=True)
    row = env.db.one("SELECT * FROM models WHERE id='fable-5.1'")
    assert (row["price_in_per_1m"], row["price_out_per_1m"]) == (80_118 * SOM, 400_590 * SOM)
    assert row["provider"] == "cluster" and row["upstream_name"] == "qwen"
    assert row["ref_price_in_usd"] == row["ref_price_out_usd"] == 0
