"""A failed Image Pro picture is drawn by OR's Gemini image row, still at 2K (2026-12-08).

In the week before, 36 of 132 Image Pro requests failed (502/503 from the cluster's browser
accounts, besides refusals) with nothing behind them. OR's row asks Gemini for 2K on a new picture;
an edit comes back at ~1024 px and the gateway doubles it, as the cluster does.
"""
import asyncio
import base64
import dataclasses
import io

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from PIL import Image

from app import capacity, image_upscale
from .conftest import add_key, add_model, add_user, bearer


def _picture(w, h, fmt="PNG"):
    out = io.BytesIO()
    Image.new("RGB", (w, h), (40, 90, 200)).save(out, fmt)
    return base64.b64encode(out.getvalue()).decode()


def _size(b64):
    with Image.open(io.BytesIO(base64.b64decode(b64))) as im:
        return im.format, im.size


def _env(env, *, cluster_status=503, omni_picture=None, omni_status=200, cluster_delay=0):
    calls = {"cluster": 0, "omni": 0, "omni_body": None}
    cluster = FastAPI()

    @cluster.get("/cluster/status")
    async def status():
        return {"workers": [{"model": "image-pro", "available": True}]}

    @cluster.post("/v1/images/generations")
    @cluster.post("/v1/images/edits")
    async def cluster_img(request: Request):
        calls["cluster"] += 1
        calls["cluster_model"] = (await request.json()).get("model")
        if cluster_delay:
            await asyncio.sleep(cluster_delay)
        if cluster_status == 400:
            return JSONResponse({"error": {"message": "refused", "code": "image_refused"}}, status_code=400)
        if cluster_status != 200:
            return JSONResponse({"error": {"message": "tab failed", "code": "upstream_failed"}}, status_code=cluster_status)
        return {"data": [{"b64_json": _picture(2048, 2048, "JPEG")}], "usage": {"prompt_tokens": 10, "completion_tokens": 1000}}

    ext = FastAPI()

    @ext.post("/v1/images/generations")
    @ext.post("/v1/images/edits")
    async def omni_img(request: Request):
        calls["omni"] += 1
        calls["omni_body"] = await request.json()
        if omni_status != 200:
            return JSONResponse({"error": {"message": "no provider"}}, status_code=omni_status)
        pic = omni_picture if omni_picture is not None else _picture(1024, 768)
        return {"created": 1, "data": [pic] if isinstance(pic, dict) else [{"b64_json": pic}]}

    env.app.state.cluster_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=cluster), base_url="http://cluster")
    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ext), base_url="http://front-tunnel")
    for k, v in {"cluster_base_url": "http://cluster/v1", "fastpath_enabled": "0", "pool_api_key": "",
                 "omni_base_url": "http://front-tunnel:20128/v1", "omni_api_key": "omni-key", "omni_share": "0",
                 "omni_image_model": "omni-rasm", "omni_image_share": "50"}.items():
        env.db.set_setting(k, v)
    add_model(env, "sable-image-pro", upstream="image-pro", provider="cluster")
    add_model(env, "omni-rasm", upstream="antigravity/gemini-3.1-flash-image", provider="omni", listed=0,
              price_in=1, price_out=1)
    key, _ = add_key(env, add_user(env, balance_som=100000))
    capacity._image_balance["acc"] = 0
    return calls, key


def _draw(env, key, edit=False):
    body = {"model": "sable-image-pro", "prompt": "kulib turgan echki", "size": "1024x1024"}
    if edit:
        body["image"] = "data:image/png;base64," + _picture(512, 384)
    return env.client.post("/v1/images/edits" if edit else "/v1/images/generations", headers=bearer(key), json=body)


def test_failed_image_pro_picture_is_drawn_by_or_and_kept_at_2k(env):
    calls, key = _env(env, omni_picture=_picture(2048, 2048, "JPEG"))
    r = _draw(env, key)
    assert r.status_code == 200, r.text
    assert calls["cluster"] >= 1 and calls["omni"] == 1
    assert "image_size" not in calls["omni_body"]          # 2K did not start within OR's 30 s; ~1K is doubled
    assert calls["omni_body"]["model"] == "antigravity/gemini-3.1-flash-image"
    assert r.headers.get("x-fallback-model") == "reserve"
    assert _size(r.json()["data"][0]["b64_json"]) == ("JPEG", (2048, 2048))     # a big picture is left as drawn
    row = env.db.one("SELECT model, completion_tokens FROM usage_logs WHERE status_code=200")
    assert row["model"] == "sable-image-pro" and row["completion_tokens"] > 0      # billed as Image Pro


def test_a_small_backup_picture_is_doubled(env):
    calls, key = _env(env)                                    # OR answered at 1024x768
    r = _draw(env, key)
    assert r.status_code == 200 and _size(r.json()["data"][0]["b64_json"]) == ("JPEG", (2048, 1536))


def test_failed_image_pro_edit_is_redrawn_and_doubled(env):
    calls, key = _env(env, cluster_status=502)
    r = _draw(env, key, edit=True)
    assert r.status_code == 200, r.text
    assert calls["omni"] == 1 and str(calls["omni_body"].get("image", "")).startswith("data:image/png")
    assert "image_size" not in calls["omni_body"]
    assert _size(r.json()["data"][0]["b64_json"]) == ("JPEG", (2048, 1536))


def test_a_refusal_is_not_redrawn_elsewhere(env):
    calls, key = _env(env, cluster_status=400)
    r = _draw(env, key, edit=True)
    assert r.status_code == 400 and calls["omni"] == 0


def test_a_backup_picture_that_cannot_be_sized_fails_and_is_not_billed(env):
    calls, key = _env(env, omni_picture={"url": "https://example.invalid/p.png"})
    r = _draw(env, key, edit=True)
    assert r.status_code == 502 and calls["omni"] == 1
    assert env.db.one("SELECT COUNT(*) n FROM usage_logs WHERE status_code=200")["n"] == 0


def test_a_working_image_pro_never_touches_or(env):
    calls, key = _env(env, cluster_status=200)
    r = _draw(env, key)
    assert r.status_code == 200 and calls["omni"] == 0


def test_upscale_keeps_the_shape_and_skips_big_pictures():
    assert _size(image_upscale.upscale_b64(_picture(1000, 750))) == ("JPEG", (2000, 1500))
    assert image_upscale.upscale_b64(_picture(1600, 900)) is None


# --- what Pillow may parse (security audit 2026-12-09) -------------------------------------------------------------

def test_upscale_reads_the_four_picture_formats():
    for fmt in image_upscale.FORMATS:
        big = image_upscale.upscale_b64(_picture(300, 200, fmt))
        assert _size(big) == ("JPEG", (600, 400)), fmt


def test_upscale_refuses_other_formats():
    """TIFF, BMP, PDF... are not drawn pictures: Pillow's decoders for them never run on a provider's bytes."""
    for fmt in ("TIFF", "BMP", "PDF"):
        try:
            image_upscale.upscale_b64(_picture(300, 200, fmt))
        except image_upscale.UpscaleError as e:
            assert "unreadable picture" in str(e)
        else:
            raise AssertionError(f"{fmt} was parsed")


def test_api_image_pins_a_pillow_without_known_advisories():
    import pathlib
    import re
    dockerfile = pathlib.Path(__file__).resolve().parents[2] / "docker" / "api" / "Dockerfile"
    (major,) = re.findall(r"pillow==(\d+)\.", dockerfile.read_text())
    assert int(major) >= 13     # 12.0.0 had 100 published advisories


def test_a_cluster_that_hangs_is_given_up_and_the_backup_draws(env, monkeypatch):
    # 2026-12-20: a hung Gemini tab held a picture 204 s; past the limit the backup draws
    monkeypatch.setattr(env.app.state, "config", dataclasses.replace(env.app.state.config, image_pro_cluster_timeout=1))
    calls, key = _env(env, cluster_status=200, cluster_delay=3)
    r = _draw(env, key)
    assert r.status_code == 200, r.text
    assert calls["cluster"] == 1 and calls["omni"] == 1
    assert env.db.one("SELECT error FROM usage_logs WHERE status_code=504")["error"] == "upstream_timeout"


def test_image_pro_asks_the_cluster_for_any_browser_account(env):
    env.db.set_setting("image_pro_base", "auto")
    calls, key = _env(env, cluster_status=200)
    assert _draw(env, key).status_code == 200 and calls["cluster_model"] == "auto"


# --- the free-allowance model as a stand-in, and its own stand-ins (2026-12-24) ---
def _with_free(env, monkeypatch, *, status=200, code=0, message="no", ready=True, **kw):
    from app import catalog, image_free
    calls, key = _env(env, **kw)
    calls["free"], calls["free_form"] = 0, ""
    inner = env.app.state.ext_http

    async def handle(request):
        if request.url.host != "api.cloudflare.com":
            r = await inner.request(request.method, str(request.url), content=request.content, headers=dict(request.headers))
            return httpx.Response(r.status_code, content=r.content, headers={"content-type": r.headers["content-type"]})
        calls["free"] += 1
        calls["free_form"] = request.content.decode()
        if status != 200:
            return httpx.Response(status, json={"errors": [{"code": code, "message": message}]})
        return httpx.Response(200, json={"result": {"image": _picture(1024, 1024, "JPEG")}})

    env.app.state.ext_http = httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url="http://front-tunnel")
    monkeypatch.setattr(image_free, "_rest", ("", 0.0))
    if ready:
        env.db.set_setting("image_free_account", "0123456789abcdef" * 2)
        env.db.set_setting("image_free_key", "free-key")
    add_model(env, "sable-image", upstream=catalog.FREE_IMAGE_UPSTREAM, provider="external", price_in=0)
    return key, calls


def _new(env, key, model, size="1024x1024"):
    return env.client.post("/v1/images/generations", headers=bearer(key), json={"model": model, "prompt": "echki", "size": size})


def test_image_pro_has_a_second_stand_in_of_the_same_size(env, monkeypatch):
    key, calls = _with_free(env, monkeypatch, omni_status=503)
    r = _new(env, key, "sable-image-pro", "2048x1152")          # a size only Image Pro takes
    assert r.status_code == 200, r.text
    assert (calls["cluster"], calls["omni"], calls["free"]) == (1, 1, 1)
    assert _size(r.json()["data"][0]["b64_json"])[1] == (2048, 2048)
    assert 'name="width"\r\n\r\n1792' in calls["free_form"]


def test_image_pro_edits_and_a_missing_key_end_at_the_first_stand_in(env, monkeypatch):
    key, calls = _with_free(env, monkeypatch, omni_status=503, ready=False)
    assert _new(env, key, "sable-image-pro").status_code >= 500 and calls["free"] == 0
    env.db.set_setting("image_free_account", "0123456789abcdef" * 2)
    env.db.set_setting("image_free_key", "free-key")
    assert _draw(env, key, edit=True).status_code >= 500 and calls["free"] == 0


@pytest.mark.parametrize("status, code", [(429, 3036), (429, 3040), (500, 0), (401, 10000)])
def test_the_free_model_is_drawn_by_or_when_it_cannot(env, monkeypatch, status, code):
    key, calls = _with_free(env, monkeypatch, status=status, code=code)
    r = _new(env, key, "sable-image")
    assert r.status_code == 200, r.text
    assert (calls["free"], calls["omni"], calls["cluster"]) == (1, 1, 0)


def test_then_by_the_browser_accounts(env, monkeypatch):
    key, calls = _with_free(env, monkeypatch, status=500, omni_status=503, cluster_status=200)
    assert _new(env, key, "sable-image").status_code == 200
    assert (calls["free"], calls["omni"], calls["cluster"]) == (1, 1, 1)


def test_a_refused_description_goes_nowhere_else(env, monkeypatch):
    key, calls = _with_free(env, monkeypatch, status=400, message="flagged as NSFW")
    assert _new(env, key, "sable-image").status_code == 400
    assert calls["omni"] == calls["cluster"] == 0


def test_a_stand_in_takes_the_nearest_shape():
    from app import ext_media
    assert [ext_media.nearest_size(v) for v in ("2048x2048", "16:9", "9:16", "1200x900", None, "auto", "0x5")] == [
        "1024x1024", "1792x1024", "1024x1792", "1536x1152", "1024x1024", "1024x1024", "1024x1024"]
