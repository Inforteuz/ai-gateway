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


def test_a_mistyped_path_names_the_endpoint_that_was_meant(env):
    """A developer's request to a wrong path gets the right one in the error (owner, 2026-12-17)."""
    chat = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    cases = [("post", "/chat/completions", chat, "POST /v1/chat/completions"),
             ("post", "/v1/chat/completion", chat, "POST /v1/chat/completions"),
             ("post", "/api/v1/messages", {"model": "m", "max_tokens": 5, "messages": []}, "POST /v1/messages"),
             ("post", "/v1/v1/responses", {"model": "m", "input": "hi"}, "POST /v1/responses"),
             ("get", "/v1/chat/completions", None, "POST /v1/chat/completions"),
             ("get", "/v1/model", None, "GET /v1/models"),
             ("post", "/v1/image/generations", {"prompt": "cat"}, "POST /v1/images/generations"),
             ("post", "/v1/images", {"prompt": "cat", "size": "1024x1024"}, "POST /v1/images/generations"),
             ("post", "/v1", chat, "POST /v1/chat/completions"),
             ("post", "/v1", {"model": "m", "messages": []}, "POST /v1/chat/completions")]
    for method, path, body, hint in cases:
        r = getattr(env.client, method)(path, **({"json": body} if body is not None else {}))
        if r.status_code == 405:      # a real path, wrong method (with the site build mounted: 404)
            assert r.json()["error"]["message"] == f"Method not allowed: {method.upper()} {path}. Did you mean {hint}?"
            continue
        assert r.status_code == 404, (path, r.status_code)
        assert r.json()["error"]["message"] == f"Unknown URL: {method.upper()} {path}. Did you mean {hint}?", path
    anthropic = env.client.post("/v1", json={"model": "m", "messages": []}, headers={"anthropic-version": "2023-06-01"})
    assert anthropic.json()["error"]["message"].endswith("Did you mean POST /v1/messages?")
    nothing = env.client.post("/v1/no-such-thing", json={})
    assert nothing.json()["error"]["message"].endswith("for example POST /v1/chat/completions.")


def test_with_the_site_build_a_post_without_v1_gets_the_hint(tmp_path):
    from fastapi.testclient import TestClient

    from app import main
    from app.main import create_app  # noqa: F401  (the real handlers are tested through env above)
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from app.common import ApiError

    (tmp_path / "index.html").write_text("<title>AI Gateway</title>")
    app = FastAPI()

    @app.post("/v1/chat/completions")
    def chat():
        return {}

    @app.exception_handler(ApiError)
    async def api_error(request, exc):
        return JSONResponse(exc.body(english=main._english(request)), status_code=exc.status)

    main._mount_spa(app, tmp_path)
    client = TestClient(app)
    r = client.post("/chat/completions", json={"model": "m", "messages": []})
    assert r.status_code == 404
    assert r.json()["error"]["message"].endswith("Did you mean POST /v1/chat/completions?")
    assert client.post("/app/catalog", json={}).status_code == 405       # the site's own pages keep 405
