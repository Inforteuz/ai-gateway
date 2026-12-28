"""FastAPI app: /v1 (OpenAI-compatible API), /portal (panel API), optionally the React build directory."""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
import os
import secrets
import socket
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import access_log, billing, branding, fastpath, fx, gemini_web_watch, model_probe, or_web_watch, pelican
from . import gateway, monitor, routes_account, routes_admin, routes_auth, routes_instances, routes_monitor, routes_playground, routes_referral
from . import avatar, geoip, image_jobs, inactive_accounts, media_tools, notifications, support, videos
from . import topup_telegram
from . import routes_security
from .vnc import TicketStore
from . import cluster_watch, media_plan, model_discovery
from .common import ApiError
from .config import Config
from .db import from_config
from . import abuse
from .bodylimit import BodySizeLimit
from .ratelimit import SlidingWindow


log = logging.getLogger("main")

# Portal 422 texts by field (translated in the frontend, i18n keys = these Uzbek sentences)
PORTAL_FIELD_ERRORS = {
    "email": "Email manzili noto‘g‘ri.",
    "password": "Parol juda qisqa yoki noto‘g‘ri (kamida 8 belgi).",
    "new": "Parol juda qisqa yoki noto‘g‘ri (kamida 8 belgi).",
    "name": "Ism juda uzun yoki bo‘sh.",
    "amount": "Summa noto‘g‘ri.",
}

LEASE_INTERVAL = 20   # seconds; billing.LEASE_STALE_SECONDS must stay well above it


async def _lease_loop(app: FastAPI) -> None:
    """Heartbeat for this process's reservations + release of orphaned ones (dead process, expired)."""
    from fastapi.concurrency import run_in_threadpool
    while True:
        await asyncio.sleep(LEASE_INTERVAL)
        try:
            n = await run_in_threadpool(billing.sweep_reservations, app.state.db, app.state.instance_id)
            if n:
                log.warning("released %d orphaned reservation(s)", n)
        except Exception as e:
            log.warning("reservation sweep failed: %s", type(e).__name__)


def create_app(config: Config | None = None, http_client: httpx.AsyncClient | None = None) -> FastAPI:
    config = config or Config()
    access_log.configure()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = [asyncio.create_task(gateway.janitor(app)), asyncio.create_task(_lease_loop(app)),
                 # /v1/videos queue; its first pass also fails jobs a previous process left running
                 asyncio.create_task(videos.worker(app)),
                 asyncio.create_task(media_tools.caretaker(app)),
                 # keeps catalog prices at the day's USD rate (app/fx.py)
                 asyncio.create_task(fx.loop(app)),
                 # archives sign-ups that never did anything (app/inactive_accounts.py)
                 asyncio.create_task(inactive_accounts.loop(app)),
                 # keeps the offline IP -> place database fresh (app/geoip.py)
                 asyncio.create_task(geoip.loop(app))]
        image_task = asyncio.create_task(image_jobs.worker(app))
        tasks.append(image_task)
        cluster_task = None
        if config.monitor_enabled:
            tasks.append(asyncio.create_task(monitor.loop(app)))
            # hourly speed check of the second source's models (app/model_probe.py)
            tasks.append(asyncio.create_task(model_probe.loop(app)))
            # the owner's Gemini web accounts behind the pool: Telegram when one needs new cookies
            tasks.append(asyncio.create_task(gemini_web_watch.loop(app)))
            # signed-in web accounts in the background router: Telegram when one is signed out
            tasks.append(asyncio.create_task(or_web_watch.loop(app)))
            tasks.append(asyncio.create_task(model_discovery.loop(app)))
            # picture and clip models return to the catalog once their plan pays again (app/media_plan.py)
            tasks.append(asyncio.create_task(media_plan.loop(app)))
            # the flagships draw the same picture every hour (app/pelican.py)
            tasks.append(asyncio.create_task(pelican.loop(app)))
            # Cluster providers can fail independently — monitor them
            # separately from ollama and announce outages.
            cluster_task = asyncio.create_task(cluster_watch.loop(app))
            tasks.append(cluster_task)
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(image_task, *([cluster_task] if cluster_task else []), return_exceptions=True)
            try:
                billing.unregister_instance(app.state.db, app.state.instance_id)
            except Exception as e:
                log.warning("could not unregister instance: %s", type(e).__name__)
            await app.state.notify_http.aclose()
            await app.state.ext_http.aclose()
            await app.state.cluster_http.aclose()
            if http_client is None:
                await app.state.http.aclose()
            app.state.db.close()

    app = FastAPI(title=f"{branding.BRAND_NAME} API", version="1.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    s = app.state
    s.config = config
    s.db = from_config(config)
    # Identifies this process's reservations; orphans of dead processes are released, live ones are kept.
    s.instance_id = f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(4)}"
    billing.register_instance(s.db, s.instance_id)
    billing.sweep_reservations(s.db, s.instance_id)
    s.http = http_client or httpx.AsyncClient(limits=httpx.Limits(max_connections=50, max_keepalive_connections=10))
    s.sem = asyncio.Semaphore(config.max_concurrent)
    s.ext_http = httpx.AsyncClient(limits=httpx.Limits(max_connections=40, max_keepalive_connections=8))
    s.ext_sem = asyncio.Semaphore(config.ext_concurrent)
    s.cluster_http = httpx.AsyncClient(limits=httpx.Limits(max_connections=40, max_keepalive_connections=8))
    s.cluster_sem = asyncio.Semaphore(config.cluster_concurrent)
    s.canned_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastpath.make_app()), base_url="http://canned")
    s.canned_sem = asyncio.Semaphore(256)
    s.inflight = {}
    s.open_tickets = set()
    s.image_wakeup = asyncio.Event()
    s.route_backoff = {}
    s.route_outcomes = {}
    s.vnc_tickets = TicketStore()  # admin VNC: one-time tickets (the backend is a single process)
    s.rpm = SlidingWindow(60)
    s.auth_limiter = SlidingWindow(15 * 60)
    s.signup_limiter = SlidingWindow(3600)
    # Separate per-IP rate limit: prevents multiplying throughput by spreading
    # one key across many machines.
    s.ip_rpm = SlidingWindow(60)
    # /v1/videos status and download reads, apart from the request limit (videos._reader)
    s.video_poll = SlidingWindow(60)
    # support chat messages per IP, across accounts (support._check_limits)
    s.support_ip = SlidingWindow(60)
    # Which IPs use each key — to detect shared keys
    s.sharing = abuse.SharingTracker(window=3600)
    s.status_cache = (0.0, False)
    s.reject_log_last = {}
    s.notify_http = httpx.AsyncClient(timeout=10.0)
    s.health = {"state": "unknown", "ts": 0, "latency_ms": None, "error": None, "since": 0, "streak": 0, "first_fail": 0}

    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-SF-Session"],
        expose_headers=["Location", "X-Request-Id", "X-SF-Cost", "X-SF-Balance", "Retry-After",
                        "X-Fallback-Model", "X-SF-Routed-Model", "X-SF-Route-Reason", "X-SF-Cache"], max_age=600,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        # A pelican drawing (app/pelican.py) sets its own frame-ancestors: X-Frame-Options
        # would compare against its sandboxed, opaque origin and block our own status page.
        if "frame-ancestors" not in response.headers.get("content-security-policy", ""):
            response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/portal"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # Outermost: caps request bodies also when they arrive chunked (no Content-Length)
    app.add_middleware(BodySizeLimit, api_limit=max(config.max_body_bytes, config.max_multimodal_bytes),
                       default_limit=config.max_body_bytes)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        # /v1 is read by other people's programs and their logs: answer it in English.
        # The panel (/portal) keeps the Uzbek wording its users expect.
        return JSONResponse(exc.body(english=_english(request)),
                            status_code=exc.status, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first.get("loc", []) if p not in ("body", "query"))
        english = _english(request)
        if english:   # API clients get the precise pydantic reason, in English
            message = f"{loc}: {first.get('msg', 'invalid value')}" if loc else first.get("msg", "Invalid request")
        else:
            # The site shows this text to people: a short fixed sentence the frontend translates,
            # not pydantic's English internals ("value is not a valid email address: ...").
            field = loc.split(".")[-1] if loc else ""
            message = PORTAL_FIELD_ERRORS.get(field, "Maydonlar noto‘g‘ri to‘ldirilgan. Tekshirib, qayta yuboring.")
        body = {"message": message, "type": "invalid_request_error", "code": "validation_error"}
        if not english and loc:
            body["field"] = loc.split(".")[-1]
        return JSONResponse({"error": body}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        english = _english(request)
        hint = await _endpoint_hint(request) if english and exc.status_code == 405 else None
        if exc.status_code == 404:
            message = await _not_found_en(request) if english else "Manzil topilmadi."
        elif hint:
            message = f"Method not allowed: {request.method} {request.url.path}. Did you mean {hint}?"
        else:
            message = str(exc.detail)
        return JSONResponse({"error": {"message": message, "type": "invalid_request_error", "code": code}},
                            status_code=exc.status_code, headers=getattr(exc, "headers", None))

    app.include_router(gateway.router)
    app.include_router(videos.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_account.router)
    app.include_router(routes_security.router)
    app.include_router(routes_security.admin_router)
    app.include_router(avatar.router)
    app.include_router(notifications.router)
    app.include_router(notifications.admin_router)
    app.include_router(support.router)
    app.include_router(support.admin_router)
    app.include_router(routes_admin.router)
    app.include_router(routes_referral.router)
    app.include_router(routes_referral.admin_router)
    app.include_router(routes_monitor.admin_router)
    app.include_router(routes_monitor.public_router)
    app.include_router(routes_instances.router)
    app.include_router(routes_playground.router)
    app.include_router(routes_instances.ws_router)
    app.include_router(topup_telegram.router)
    app.include_router(topup_telegram.admin_router)

    @app.get("/portal/health")
    def health():
        s.db.scalar("SELECT 1")
        return {"ok": True}

    if config.static_dir:
        _mount_spa(app, Path(config.static_dir))
    return app


def _english(request: Request) -> bool:
    """Errors in English for everything that is not the panel's own API.

    /portal is read by the site, which translates the Uzbek text for its users. Anything else
    (/v1, a mistyped API path, the bare API host) is read by programs and developers: English.
    """
    path = request.url.path
    return not (path == "/portal" or path.startswith("/portal/"))


async def _not_found_en(request: Request) -> str:
    """Names what was asked for, so a wrong path or method is visible in the client's log, and
    the endpoint that was probably meant (owner, 2026-12-17: a hint for the developer)."""
    where = f"Unknown URL: {request.method} {request.url.path}."
    hint = await _endpoint_hint(request)
    if hint:
        return f"{where} Did you mean {hint}?"
    return f"{where} API endpoints start with /v1, for example POST /v1/chat/completions."


def _api_routes(app) -> dict[str, set[str]]:
    """The API's fixed endpoints (no path parameters) and their methods."""
    routes = getattr(app.state, "api_routes", None)
    if routes is None:
        routes = {}

        def walk(items) -> None:
            for r in items:
                inner = getattr(r, "original_router", None)   # newer FastAPI keeps included routers whole
                if inner is not None:
                    walk(inner.routes)
                    continue
                path, methods = getattr(r, "path", "") or "", getattr(r, "methods", None) or set()
                if path.startswith("/v1/") and "{" not in path and getattr(r, "name", "") != "spa":
                    routes.setdefault(path, set()).update(m for m in methods if m != "HEAD")
        walk(app.routes)
        app.state.api_routes = routes
    return routes


async def _endpoint_hint(request: Request) -> str | None:
    """"POST /v1/chat/completions" for a mistyped path (/chat/completions, /v1/chat/completion,
    /api/v1/messages, GET on a POST endpoint), or, when the path says nothing, for the body's
    shape (a chat body sent to /v1). None when there is no good guess."""
    routes = _api_routes(request.app)
    raw = "/" + "/".join(part for part in request.url.path.lower().split("/") if part)
    cut = raw.rfind("/v1/")
    path = raw[cut:] if cut >= 0 else ("" if raw in ("/", "/v1") or raw.endswith("/v1") else "/v1" + raw)
    guess = None
    if path in routes:
        guess = path
    elif path:
        longer = [p for p in routes if p.startswith(path + "/")]
        close = longer or difflib.get_close_matches(path, list(routes), n=1, cutoff=0.85)
        guess = close[0] if close else None
    if guess is None:
        guess = _endpoint_for_body(await _json_body(request), request.headers)
    if guess not in routes:
        return None
    methods = routes[guess]
    method = request.method if request.method in methods else ("POST" if "POST" in methods else min(methods))
    if (method, guess) == (request.method, request.url.path):
        return None
    return f"{method} {guess}"


def _endpoint_for_body(body, headers) -> str | None:
    if not isinstance(body, dict):
        return None
    model = str(body.get("model") or "").lower()
    if isinstance(body.get("messages"), list):
        return "/v1/messages" if headers.get("anthropic-version") else "/v1/chat/completions"
    if "input" in body and model:
        return "/v1/responses"
    if isinstance(body.get("prompt"), str):
        if "seconds" in body or "video" in model:
            return "/v1/videos"
        if "size" in body or "image" in model or "rasm" in model:
            return "/v1/images/generations"
        return "/v1/completions"
    return None


async def _json_body(request: Request):
    if "json" not in (request.headers.get("content-type") or ""):
        return None
    try:
        raw = await request.body()
        return json.loads(raw) if len(raw) <= 4_000_000 else None
    except Exception:       # a body already read, cut off or not JSON: no guess from it
        return None


# The console page's Content-Security-Policy (security audit 2026-12-09). Scripts come only from
# us, reCAPTCHA and the Telegram login widget; no plugins, no foreign <base>. 'unsafe-eval' is
# there only because the widget runs its data-onauth callback through new Function(); it lets
# no outside or inline script in. Images and media may
# come from any https host (model and studio results), but model Markdown no longer loads remote
# pictures (frontend/src/components/Markdown.jsx), so an answer cannot leak chat text through one.
SPA_CSP = "; ".join((
    "default-src 'self'",
    "script-src 'self' 'unsafe-eval' https://www.google.com/recaptcha/ https://www.gstatic.com/recaptcha/ https://telegram.org/js/",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' data: https://fonts.gstatic.com",
    "img-src 'self' data: blob: https:",
    "media-src 'self' data: blob: https:",
    "connect-src 'self' wss: https://www.google.com/recaptcha/",  # wss: the admin VNC socket on older Safari
    "frame-src 'self' https://www.google.com/recaptcha/ https://recaptcha.google.com/recaptcha/ https://oauth.telegram.org",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "frame-ancestors 'none'",
))


def _mount_spa(app: FastAPI, root: Path) -> None:
    """Serves the React build (Docker image, single-process setups). The brand name is put
    into index.html here so link previews and the first paint show it before the JS runs."""
    from html import escape
    from fastapi.responses import HTMLResponse
    from . import branding

    brand = escape(branding.BRAND_NAME)
    page = (root / "index.html").read_text(encoding="utf-8") \
        .replace("<title>AI Gateway</title>", f"<title>{brand}</title>") \
        .replace('content="AI Gateway:', f'content="{brand}:')
    index_headers = {"Cache-Control": "no-cache", "Content-Security-Policy": SPA_CSP}

    # Every method: a POST to a mistyped API path must get "unknown URL" (404), not the
    # catch-all's "Method Not Allowed". Real routes are registered first and still win.
    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
                   include_in_schema=False)
    async def spa(path: str, request: Request):
        if path.startswith(("v1/", "portal/")) or path in ("v1", "portal"):
            raise ApiError(404, "not_found", "Manzil topilmadi.", en=await _not_found_en(request))
        if request.method not in ("GET", "HEAD"):
            # A POST to an API path without /v1 (base URL set to the bare host) gets the endpoint it meant
            if _english(request) and await _endpoint_hint(request):
                raise ApiError(404, "not_found", "Manzil topilmadi.", en=await _not_found_en(request))
            raise StarletteHTTPException(405)
        candidate = (root / path).resolve()
        if path and candidate.is_file() and root.resolve() in candidate.parents:
            # version.json names the build being served; open pages poll it to offer a reload
            # (frontend/src/components/UpdateBanner.jsx), so no cache may keep an old answer.
            if path == "version.json":
                return FileResponse(candidate, headers={"Cache-Control": "no-store"})
            return FileResponse(candidate)
        return HTMLResponse(page, headers=index_headers)
