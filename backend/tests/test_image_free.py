"""The picture model on a free daily allowance (app/image_free.py), against a stand-in for its source."""
import base64
import itertools

import httpx
import pytest

from app import catalog, image_free, media_plan, prompt_boost

from .conftest import SOM, add_key, add_model, add_user, bearer, wallet
from .test_instances_admin import as_admin

ACCOUNT, KEY = "0123456789abcdef" * 2, "free-pictures-key"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x07" * 64
PICTURE = 100_000 * SOM          # price_out_per_1m
_n = itertools.count()


@pytest.fixture
def source(env, monkeypatch):
    seen = {"calls": [], "answers": []}

    def handle(request):
        seen["calls"].append({"url": str(request.url), "auth": request.headers["authorization"],
                              "type": request.headers["content-type"], "body": request.content.decode()})
        status, body = seen["answers"].pop(0) if seen["answers"] else (200, None)
        if body is None:
            body = {"success": True, "errors": [], "result": {"image": base64.b64encode(PNG).decode()}}
        return httpx.Response(status, json=body)

    async def enhance(state, settings, prompt, system):
        return f"detailed {prompt}"

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(prompt_boost, "enhance", enhance)
    monkeypatch.setattr(image_free, "_rest", ("", 0.0))
    add_model(env, "sable-image", upstream=catalog.FREE_IMAGE_UPSTREAM, provider="external", listed=0, price_in=0, price_out=PICTURE)
    return seen


def turn_on(env):
    env.db.set_setting("image_free_account", ACCOUNT)
    env.db.set_setting("image_free_key", KEY)
    image_free.sync(env.db)


def draw(env, **body):
    uid = add_user(env, f"p{next(_n)}@test.uz", balance_som=12_000)
    r = env.client.post("/v1/images/generations", headers=bearer(add_key(env, uid)[0]),
                        json={"model": "sable-image", "prompt": "qizil qayiq", **body})
    return r, uid


def refused(code, text, status=429):
    return status, {"success": False, "result": None, "errors": [{"code": code, "message": text}]}


def test_a_picture_is_drawn_and_billed(env, source):
    turn_on(env)            # the external source itself is not configured here: this model does not need it
    r, uid = draw(env, size="1536x1024")
    assert r.status_code == 200, r.text
    assert base64.b64decode(r.json()["data"][0]["b64_json"]) == PNG
    call = source["calls"][0]
    assert ACCOUNT in call["url"] and call["url"].endswith("/flux-2-klein-4b") and call["auth"] == f"Bearer {KEY}"
    assert call["type"].startswith("multipart/form-data")
    for name, value in (("prompt", "detailed qizil qayiq"), ("width", "1536"), ("height", "1024")):
        assert f'name="{name}"\r\n\r\n{value}\r\n' in call["body"]
    assert wallet(env, uid)[0] < 12_000 * SOM
    assert "flux" not in r.text.lower() and "cloudflare" not in r.text.lower()


def test_only_the_pictures_that_came_are_billed(env, source):
    turn_on(env)
    one, a = draw(env)
    source["answers"] = [(200, None), refused(3040, "Capacity temporarily exceeded"), (200, None)]
    r, b = draw(env, n=3)
    assert len(r.json()["data"]) == 2
    spent = [12_000 * SOM - wallet(env, u)[0] for u in (a, b)]
    assert spent[1] == 2 * spent[0] > 0


def test_a_used_up_day_is_not_asked_again_and_costs_nothing(env, source):
    turn_on(env)
    source["answers"] = [refused(3036, "You have used up your daily free allocation of 10,000 neurons.")]
    for _ in range(2):
        r, uid = draw(env)
        assert r.status_code == 429 and r.json()["error"]["code"] == "daily_limit"
        assert 60 <= int(r.headers["retry-after"]) <= 86400 + 60
        assert wallet(env, uid)[0] == 12_000 * SOM
    assert len(source["calls"]) == 1
    env.db.set_setting("image_free_key", "another-key")      # a new key is asked at once
    assert draw(env)[0].status_code == 200


def test_the_day_ends_at_midnight_utc():
    assert image_free._next_day(86400 * 100 + 5) == 86400 * 101 + 60


@pytest.mark.parametrize("answer, status, code", [
    (refused(3040, "Capacity temporarily exceeded"), 429, "rate_limited"),
    (refused(10000, "Authentication error", 401), 503, "model_unavailable"),
    (refused(3030, "Input prompt contains NSFW content", 400), 400, "content_refused"),
    ((200, {"result": {"image": base64.b64encode(b"<html>").decode()}}), 502, "upstream_failed"),
    ((200, {"result": {}}), 502, "upstream_failed"),
    ((500, {"errors": []}), 502, "upstream_failed")])
def test_failures(env, source, answer, status, code):
    turn_on(env)
    source["answers"] = [answer]
    r, uid = draw(env)
    assert (r.status_code, r.json()["error"]["code"]) == (status, code)
    assert KEY not in r.text and wallet(env, uid)[0] == 12_000 * SOM


def test_what_it_cannot_do(env, source):
    turn_on(env)
    head = bearer(add_key(env, add_user(env, f"p{next(_n)}@test.uz", balance_som=12_000))[0])
    chat = env.client.post("/v1/chat/completions", headers=head, json={"model": "sable-image", "messages": [{"role": "user", "content": "hi"}]})
    assert chat.status_code == 400 and chat.json()["error"]["code"] == "unsupported_endpoint"
    assert draw(env, size="10x10")[0].status_code == 400 and draw(env, n=9)[0].status_code == 400
    assert source["calls"] == []


def test_the_catalog_follows_the_settings(env, source):
    as_admin(env)

    def put(**body):
        return env.client.put("/portal/admin/settings", headers={"X-SF-CSRF": "1"}, json=body)

    def listed():
        return bool(env.db.scalar("SELECT listed FROM models WHERE id='sable-image'"))

    assert put(image_free_account=ACCOUNT.upper()).status_code == 200 and not listed()
    r = put(image_free_key=f" {KEY} ")
    assert listed() and KEY not in r.text
    assert (r.json()["image_free_account"], r.json()["image_free_key_set"]) == (ACCOUNT, True)
    put(image_free_key="")                         # an empty field keeps the stored key
    assert listed() and env.db.get_settings()["image_free_key"] == KEY
    assert put(image_free_account="not-an-id").status_code == 422
    put(clear_image_free_key=True)
    assert not listed() and env.client.get("/portal/admin/settings").json()["image_free_key_set"] is False


def test_the_paid_plan_running_out_does_not_take_it_away(env, source):
    turn_on(env)
    assert media_plan.hide(env.db, catalog.FREE_IMAGE_UPSTREAM) == []
    assert catalog.FREE_IMAGE_UPSTREAM not in catalog.PLAN_MEDIA_UPSTREAMS
    assert env.db.scalar("SELECT listed FROM models WHERE id='sable-image'") == 1
