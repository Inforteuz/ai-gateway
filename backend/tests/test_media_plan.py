"""A picture or clip model leaves the catalog when its prepaid plan is used up and comes back alone
(app/media_plan.py). Owner, 2026-12-23: the plan's credits ran out while the catalog still offered its models."""
import asyncio
import time

import httpx
import pytest

from app import catalog, media_plan, model_gate
from .conftest import SOM, add_key, add_model, add_user, bearer, wallet
from .test_ext_media import source  # noqa: F401  (fixture)
from .test_videos import run_one

H = 3600
USED_UP = (429, {"code": "insufficient_quota", "message": "quota has been exhausted"})
BURST = (429, {"code": "Throttling.RateQuota", "message": "slow down"})
DEAD_KEY = (401, {"code": "InvalidApiKey", "message": "invalid"})


@pytest.fixture
def plan(env, source, monkeypatch):  # noqa: F811
    """Two accounts whose answers the test sets: `first` and `second` hold (status, body); chat has its own."""
    answers = {"first": USED_UP, "second": USED_UP, "chat": USED_UP, "asked": [], "told": []}

    async def handler(request):
        account = "first" if request.headers["authorization"].endswith("plan-key") else "second"
        chat = request.url.path.endswith("/chat/completions")
        answers["asked"].append((account, "chat" if chat else "media"))
        if answers["chat" if chat else account] == "cut":
            raise httpx.WriteError("broken pipe", request=request)
        status, body = answers["chat" if chat else account]
        return httpx.Response(status, json=body)

    async def tell(app, text):
        answers["told"].append(text)
        return True, ""
    monkeypatch.setattr(media_plan.monitor, "send_telegram", tell)
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    env.db.set_setting("external_backup_base_url", "https://second.example/v1")
    env.db.set_setting("external_backup_api_key", "other")
    env.db.set_setting("video_max_concurrent", "0")
    answers["uid"] = add_user(env, balance_som=50_000)
    answers["key"] = add_key(env, answers["uid"])[0]
    return answers


def listed(env, mid):
    return env.db.one("SELECT listed FROM models WHERE id=?", (mid,))["listed"]


def picture(env, plan):
    return env.client.post("/v1/images/generations", headers=bearer(plan["key"]), json={"model": "image-x", "prompt": "x"})


def clip(env, plan):
    env.client.post("/v1/videos", headers=bearer(plan["key"]), json={"model": "clip-x", "prompt": "x"})
    run_one(env)


def check(env, t=None):
    env.db._settings_cache = None
    return asyncio.run(media_plan.check(env.app, t))


def test_a_used_up_plan_takes_the_picture_model_off_the_catalog(env, plan):
    r = picture(env, plan)
    assert r.status_code == 503 and r.json()["error"]["code"] == "model_unavailable"
    assert [a for a, _ in plan["asked"]] == ["first", "second"]
    assert listed(env, "image-x") == 0 and listed(env, "clip-x") == 1       # what is left may pay for the other
    assert wallet(env, plan["uid"]) == (50_000 * SOM, 0)
    assert "image-x" not in [m["id"] for m in env.client.get("/v1/models", headers=bearer(plan["key"])).json()["data"]]
    assert "image-x" not in [m["id"] for m in env.client.get("/portal/models").json()["items"]]


def test_a_used_up_plan_takes_the_clip_model_off_and_returns_the_money(env, plan):
    clip(env, plan)
    assert listed(env, "clip-x") == 0 and listed(env, "image-x") == 1
    assert wallet(env, plan["uid"]) == (50_000 * SOM, 0)


@pytest.mark.parametrize("first, second", [(USED_UP, BURST), (BURST, USED_UP), (BURST, BURST), (USED_UP, (500, {})),
                                           ((400, {"code": "DataInspectionFailed"}), USED_UP)])
def test_one_account_that_may_still_pay_keeps_the_model(env, plan, first, second):
    plan["first"], plan["second"] = first, second
    picture(env, plan)
    clip(env, plan)
    assert listed(env, "image-x") == 1 and listed(env, "clip-x") == 1


def test_a_dead_key_and_a_used_up_plan_count_together(env, plan):
    plan["first"] = DEAD_KEY
    picture(env, plan)
    assert listed(env, "image-x") == 0


def test_a_renewed_plan_brings_every_model_back_at_once(env, plan):
    add_model(env, "spare-chat", upstream="chat-model", provider="external", listed=0)
    picture(env, plan)
    clip(env, plan)
    assert check(env) == [] and check(env, int(time.time()) + 30 * 86400) == []      # still refused: stays away
    plan["chat"] = (200, {"choices": []})
    assert sorted(check(env)) == ["clip-x", "image-x"]
    assert listed(env, "image-x") == listed(env, "clip-x") == 1
    assert listed(env, "spare-chat") == 0                                            # a hidden row stays hidden


def test_an_empty_plan_takes_its_other_models_along(env, plan):
    add_model(env, "spare-chat", upstream="chat-model", provider="external", listed=0)
    picture(env, plan)
    assert listed(env, "clip-x") == 1
    assert check(env) == [] and listed(env, "clip-x") == 0
    asyncio.run(media_plan._tell(env.app))
    assert len(plan["told"]) == 1 and "clip-x, image-x" in plan["told"][0]
    plan["chat"] = (200, {"choices": []})
    assert sorted(check(env)) == ["clip-x", "image-x"]


def test_a_dead_key_that_cuts_the_connection_does_not_keep_the_model(env, plan):
    """The first account refuses while the picture is still being sent: it looks like a broken connection."""
    plan["first"] = "cut"
    clip(env, plan)
    assert plan["asked"][-1] == ("second", "media") and listed(env, "clip-x") == 0


def test_too_few_credits_for_this_model_is_retried_ever_more_rarely(env, plan):
    add_model(env, "spare-chat", upstream="chat-model", provider="external", listed=0)
    plan["chat"] = (200, {"choices": []})                   # the plan still pays for chat, not for a clip
    t = int(time.time())
    assert media_plan.hide(env.db, "wan3.0-video", t) == ["clip-x"]
    assert check(env, t + H - 5) == []
    assert check(env, t + H) == ["clip-x"]
    assert media_plan.hide(env.db, "wan3.0-video", t + H + 60) == ["clip-x"]
    assert check(env, t + 2 * H + 120) == [] and check(env, t + 3 * H + 60) == ["clip-x"]


def test_a_model_the_owner_switched_off_does_not_come_back(env, plan):
    t = int(time.time())
    media_plan.hide(env.db, "wan3.0-video", t)
    with env.db.tx() as c:
        c.execute("UPDATE models SET enabled=0 WHERE id='clip-x'")
    assert check(env, t + 2 * H) == [] and listed(env, "clip-x") == 0


def test_the_owner_is_told_once(env, plan):
    picture(env, plan)
    for _ in range(2):
        env.db._settings_cache = None
        asyncio.run(media_plan._tell(env.app))
    assert len(plan["told"]) == 1 and "image-x" in plan["told"][0]


def test_only_the_plans_media_models_are_touched(env, plan):
    assert media_plan.hide(env.db, "qwen4-max") == [] and "wan3.0-video" in catalog.EXT_MEDIA_UPSTREAMS


def test_a_renewed_model_is_not_held_back_by_its_old_failures(env, plan):
    for _ in range(3):
        clip(env, plan)
        with env.db.tx() as c:
            c.execute("UPDATE models SET listed=1 WHERE id='clip-x'")
    model_gate.forget()
    row = env.db.one("SELECT * FROM models WHERE id='clip-x'")
    assert model_gate.compute(env.db, row, env.db.get_settings()) is None
