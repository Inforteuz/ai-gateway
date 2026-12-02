"""A wrong URL outside the panel is answered in English and names what was asked for
(owner, 2026-11-29: an API client saw the Uzbek "Manzil topilmadi.")."""


def test_unknown_api_path_is_english_and_names_the_url(env):
    for path in ("/v1/chat/complete", "/chat/completions", "/v1"):
        r = env.client.post(path, json={})
        err = r.json()["error"]
        assert r.status_code in (404, 405)
        if r.status_code == 404:
            assert err["code"] == "not_found"
            assert err["message"].startswith(f"Unknown URL: POST {path}.")


def test_the_panel_keeps_its_own_wording(env):
    r = env.client.get("/portal/no-such-thing")
    assert r.status_code == 404 and r.json()["error"]["message"] == "Manzil topilmadi."


def test_with_the_site_build_mounted_any_method_gets_the_english_404(tmp_path):
    """Production serves the React build through a catch-all route; it must not turn a mistyped
    API path into 405 or 500."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from starlette.exceptions import HTTPException as StarletteHTTPException

    from app import main
    from app.common import ApiError

    (tmp_path / "index.html").write_text("<title>AI Gateway</title>")
    app = FastAPI()

    @app.exception_handler(ApiError)
    async def api_error(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(exc.body(english=main._english(request)), status_code=exc.status)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"error": {"code": exc.status_code}}, status_code=exc.status_code)

    main._mount_spa(app, tmp_path)
    client = TestClient(app)
    for method in ("get", "post"):
        r = getattr(client, method)("/v1/chat/complete")
        assert r.status_code == 404, (method, r.status_code)
        assert r.json()["error"]["message"].startswith(f"Unknown URL: {method.upper()} /v1/chat/complete.")
    assert client.get("/app/catalog").status_code == 200        # the site still loads
    assert client.post("/app/catalog").status_code == 405


def test_the_site_build_index_and_version_file_are_never_served_from_cache(tmp_path):
    """After a deploy an open page reloads into the new bundle (frontend UpdateBanner): that only
    works when index.html is revalidated and version.json is never cached."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app import main

    (tmp_path / "index.html").write_text("<title>AI Gateway</title>")
    (tmp_path / "version.json").write_text('{"version": "v2026.12.03-abc1234", "build": "x"}')
    app = FastAPI()
    main._mount_spa(app, tmp_path)
    client = TestClient(app)
    r = client.get("/version.json")
    assert r.status_code == 200 and r.json()["version"] == "v2026.12.03-abc1234"
    assert r.headers["cache-control"] == "no-store"
    for path in ("/", "/app/keys"):
        assert client.get(path).headers["cache-control"] == "no-cache"
