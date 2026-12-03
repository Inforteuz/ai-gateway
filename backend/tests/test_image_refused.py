"""An image request the provider refuses ends at once (2026-12-03).

An edit of two photos of a real person got a text refusal from Gemini on every account. Each tab
waited ~42 s, the request moved on to the next tab and ended as a 502 after four tabs and 200 s.
The refusal is now final: no other tab is tried, the tab stays healthy and the client gets 400
image_refused with a message it can act on.
"""
import asyncio

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from cluster import balancer as B
from cluster.pool import ImageRefused
from .conftest import add_key, add_model, add_user, bearer
from .test_audit_regressions import _Worker, _bal, queue_cfg  # noqa: F401  (fixture)


class _Refusing(_Worker):
    async def execute_prompt(self, prompt, timeout, **kw):
        self.total_requests += 1
        raise ImageRefused("gemini: the provider refused the image request")


def test_a_refused_image_is_not_retried_on_other_tabs(queue_cfg):
    first, second = _Refusing(model="gemini"), _Refusing(model="gemini")
    second.browser_port = 9224
    bal = _bal(first, second)
    with pytest.raises(B.Refused) as err:
        asyncio.run(bal.execute("edit this photo", "gemini", timeout_per_worker=5))
    assert err.value.status == 400 and err.value.code == "image_refused"
    assert first.total_requests + second.total_requests == 1      # one tab, not every tab
    assert first.cooldown_until == 0 and second.cooldown_until == 0  # the tab is not to blame


def test_the_client_gets_400_image_refused_and_pays_nothing(env):
    app = FastAPI()

    @app.post("/v1/images/edits")
    async def edits():
        return JSONResponse({"error": {"code": "image_refused", "message": "refused"}}, status_code=400)

    @app.post("/v1/images/generations")
    async def gen():
        return JSONResponse({"error": {"code": "image_refused", "message": "refused"}}, status_code=400)

    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cluster")
    env.db.set_setting("cluster_base_url", "http://cluster/v1")
    env.db.set_setting("fastpath_enabled", "0")
    add_model(env, "img-x", upstream="gemini", provider="cluster")
    uid = add_user(env, balance_som=1000)
    key, _ = add_key(env, uid)
    r = env.client.post("/v1/images/generations", headers=bearer(key), json={"model": "img-x", "prompt": "a portrait"})
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert err["code"] == "image_refused" and "refused" in err["message"].lower()
    row = env.db.one("SELECT status_code, cost FROM usage_logs WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,))
    assert row["status_code"] == 400 and not row["cost"]
