"""Load spill: send a request to the key pool when its browser model has no free tab.

The owner's call (2026-11-12): the pool is not offered as a model of its own; it
takes requests the browser cluster cannot start right away. Without this a request
for a busy model (qwen, the slowest, most often) waits up to 45 s in the
cluster's queue and then takes as long again to answer.

Free tabs come from the cluster's /cluster/status, cached for a few seconds: the
check runs on every cluster request and must not add a round trip to each. When
the status cannot be read, nothing is rerouted.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from fastapi.concurrency import run_in_threadpool

from . import catalog, image_free

log = logging.getLogger("gateway.capacity")

TTL = 3.0
_cache: dict = {"at": 0.0, "free": None}


async def free_tabs(state, settings) -> dict[str, int] | None:
    """{cluster model name: tabs free right now}, or None when unknown."""
    now = time.monotonic()
    if now - _cache["at"] < TTL:
        return _cache["free"]
    base = (settings.get("cluster_base_url") or "").rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    free = None
    if base:
        headers = {"User-Agent": "ai-gateway/1.0"}
        if settings.get("cluster_api_key"):
            headers["Authorization"] = f"Bearer {settings['cluster_api_key']}"
        try:
            r = await state.cluster_http.get(f"{base}/cluster/status", headers=headers, timeout=2.0)
            if r.status_code == 200:
                free = {}
                for w in r.json().get("workers") or []:
                    name = str(w.get("model") or "").lower()
                    free[name] = free.get(name, 0) + (1 if w.get("available") else 0)
        except Exception as e:      # an unreadable status must never fail the request
            log.debug("cluster status unavailable: %s", type(e).__name__)
    _cache.update(at=now, free=free)
    return free


def omni_ready(settings) -> bool:
    return bool((settings.get("omni_base_url") or "").strip() and (settings.get("omni_api_key") or "").strip())


def background_rows(settings) -> list[tuple[str, str]]:
    """(model id, provider) of the background layers, in order: the Gemini key pool, then OmniRoute
    (owner's call 2026-11-27: OmniRoute is not a model of its own either, it takes overflow and failures)."""
    rows = []
    name = (settings.get("pool_spill_model") or "").strip()
    if name and (settings.get("pool_api_key") or "").strip():
        rows.append((name, "pool"))
    name = (settings.get("omni_spill_model") or "").strip()
    if name and omni_ready(settings):
        rows.append((name, "omni"))
    return rows


async def pool_spill_target(state, db, settings, model) -> dict | None:
    """The background model to answer instead of `model`, or None to keep the cluster."""
    layers = background_rows(settings)
    if not layers:
        return None
    free = await free_tabs(state, settings)
    if free is None:
        return None
    upstream = str(model.get("upstream_name") or "").lower()
    if free.get(upstream, 1) > 0:        # free tab, or a model the status does not list
        return None
    for name, provider in layers:
        row = await run_in_threadpool(db.one, "SELECT * FROM models WHERE id=? AND enabled=1 AND provider=?", (name, provider))
        if row:
            return dict(row)
    return None


_balance = {"acc": 0}


def session_affinity(session: str | None, key_id: int, model_id: str):
    if session is None:
        return None
    return hashlib.sha256(json.dumps([key_id, model_id, session], ensure_ascii=True).encode()).digest()


def _in_share(affinity: bytes, lane: str, share: int) -> bool:
    return int.from_bytes(hashlib.sha256(affinity + lane.encode()).digest()[:8], "big") % 100 < share


# A route that failed ROUTE_SICK_FAILS of its last ROUTE_WINDOW attempts sits out ROUTE_SICK_SECONDS.
# MEASURED 2026-12-04 (72 h): Kimi Web failed 33 of 101 requests; two of its three connections had an
# expired session (401) for a day, and each failure cost the user a wasted attempt before Claude
# answered. One failure still means 30 s, as before.
ROUTE_WINDOW = 10
ROUTE_SICK_FAILS = 4
ROUTE_SICK_SECONDS = 300
ROUTE_SICK_MAX_SECONDS = 3600
# Providers whose rows are API routes with their own health (browser and local rows have theirs).
ROUTED_PROVIDERS = ("omni", "pool", "external")


def _outcomes(state, row_id: str) -> deque:
    store = getattr(state, "route_outcomes", None)
    if store is None:
        store = state.route_outcomes = {}
    return store.setdefault(row_id, deque(maxlen=ROUTE_WINDOW))


def route_ready(state, row) -> bool:
    """The route is not sitting out a backoff after its failures."""
    return getattr(state, "route_backoff", {}).get(row["id"], 0) <= time.monotonic()


def available_for_session(state, row) -> bool:
    return not state.ext_sem.locked() and route_ready(state, row)


def route_ok(state, row) -> None:
    if row.get("provider") in ROUTED_PROVIDERS:
        _outcomes(state, row["id"]).append(True)
        getattr(state, "route_sick", {}).pop(row["id"], None)


def route_failed(state, row, exc):
    if row["provider"] not in ROUTED_PROVIDERS or exc.code in ("key_concurrency", "insufficient_funds", "network_down"):
        return
    if getattr(exc, "request_side", False):
        # One client's malformed request must not rest the route for everyone (2026-12-09).
        log.info("route %s refused a request for what it sent: not counted", row["id"])
        return
    if exc.status not in (429, 502, 503, 504):
        return
    now = time.monotonic()
    outcomes = _outcomes(state, row["id"])
    outcomes.append(False)
    seconds = 5 if exc.code == "server_busy" else 30
    if not hasattr(state, "route_sick"):
        state.route_sick = {}
    rest = state.route_sick.get(row["id"])
    resting = getattr(state, "route_backoff", {}).get(row["id"], 0) > now
    if rest is not None and not resting and exc.code != "server_busy":
        # The first try after a rest failed again: the route rests twice as long, up to an hour,
        # so a route that is gone (a model dropped from its provider's catalog) costs one failed
        # request an hour instead of one every few minutes. A success ends this (route_ok).
        seconds = state.route_sick[row["id"]] = min(rest * 2, ROUTE_SICK_MAX_SECONDS)
        outcomes.clear()
        log.warning("route %s failed again after its rest: out for %ds", row["id"], seconds)
    elif list(outcomes).count(False) >= ROUTE_SICK_FAILS:
        seconds = max(seconds, ROUTE_SICK_SECONDS)
        state.route_sick[row["id"]] = seconds
        outcomes.clear()          # a fresh window when it comes back
        log.warning("route %s failed %d of its last %d attempts: out for %ds",
                    row["id"], ROUTE_SICK_FAILS, ROUTE_WINDOW, seconds)
    state.route_backoff = {model: until for model, until in getattr(state, "route_backoff", {}).items() if until > now}
    state.route_backoff[row["id"]] = max(state.route_backoff.get(row["id"], 0), now + seconds)


def omni_balance_turn(settings, affinity=None) -> bool:
    """Weighted round-robin between the browser cluster and OmniRoute (owner's call 2026-11-27:
    requests are shared between the two sources, not one kept as a spare). `omni_share` is the
    percentage OmniRoute takes; 50 alternates exactly. Per process, which is all there is."""
    try:
        share = max(0, min(100, int(settings.get("omni_share") or 0)))
    except ValueError:
        share = 0
    if share <= 0 or not omni_ready(settings):
        return False
    if affinity is not None:
        return _in_share(affinity, "omni", share)
    _balance["acc"] += share
    if _balance["acc"] >= 100:
        _balance["acc"] -= 100
        return True
    return False


def omni_big_prompt(settings, prompt_tokens: int) -> bool:
    """A large chat prompt (agent/coding turns, measured 2026-11-29: BK p50 29 s on 10k+ tokens,
    OR 4.5 s) goes to OR first instead of waiting for its round-robin turn; a failure there
    still falls back to the browser model."""
    try:
        limit = int(settings.get("omni_big_prompt_tokens") or 0)
    except ValueError:
        limit = 0
    return limit > 0 and prompt_tokens >= limit and omni_ready(settings)


async def omni_balance_target(db, settings, model, body, prompt_tokens: int = 0, *,
                              affinity=None, available=None) -> tuple[dict, str] | None:
    """(OR's row, reason) when this browser-model request goes to OR: a large prompt ("speed")
    or OR's round-robin turn ("balance"); else None."""
    name = (settings.get("omni_spill_model") or "").strip()
    if not name:
        return None
    if omni_big_prompt(settings, prompt_tokens):
        reason = "speed"
    elif omni_balance_turn(settings, affinity):
        reason = "balance"
    else:
        return None
    row = await run_in_threadpool(db.one, "SELECT * FROM models WHERE id=? AND enabled=1 AND provider='omni'", (name,))
    return (dict(row), reason) if row and (available is None or available(row)) else None


_kimi_balance = {"acc": 0}
_kimi_web_balance = {"acc": 0}


def claude_family(model) -> bool:
    """A Claude row served through OR, not one of its `-zaxira` stand-ins."""
    model = model or {}
    return ((model.get("family") or "").lower() == "claude" and model.get("provider") == "omni"
            and not str(model.get("id") or "").endswith("-zaxira"))


def on_subscription(model) -> bool:
    """Whether the row is served by the Claude subscription: a bare name or a `claude/` pin.

    A row pinned to another provider (Claude Sonnet 4.5 on `kiro/` since 2026-12-01, when the
    subscription answered 404 for it) never touched the subscription, so neither its hourly
    cap nor the Kimi share applies to it."""
    upstream = str((model or {}).get("upstream_name") or "")
    return "/" not in upstream or upstream.startswith("claude/")


def claude_real_last_hour(db) -> int:
    """Claude answers routed to a real Claude row (not a stand-in) within the last hour."""
    row = db.one("""SELECT COUNT(*) AS n FROM usage_logs WHERE created_at >= ?
                    AND attribution::jsonb->>'route_model' LIKE ?
                    AND attribution::jsonb->>'route_model' NOT LIKE ?""",
                 (int(time.time()) - 3600, "claude-%", "%-zaxira"))
    return int(row["n"]) if row else 0


def claude_kimi_turn(settings, affinity=None) -> bool:
    """Weighted round-robin: `claude_kimi_share` % of Claude requests go to Kimi."""
    try:
        share = max(0, min(100, int(settings.get("claude_kimi_share") or 0)))
    except ValueError:
        share = 0
    if share <= 0:
        return False
    if affinity is not None:
        return _in_share(affinity, "kimi", share)
    _kimi_balance["acc"] += share
    if _kimi_balance["acc"] >= 100:
        _kimi_balance["acc"] -= 100
        return True
    return False


_own_balance = {"acc": 0}


def own_turn(settings, affinity=None) -> bool:
    """Inside the share that leaves the subscription, the turn of the model's own stand-in on a
    paid provider. `claude_own_share` is a percentage of ALL Claude requests (owner's call
    2026-12-06: 20% real Claude, 10% szsz.me, 70% Kimi = claude_kimi_share 80, claude_own_share 10);
    the rest of the leaving share goes to Kimi. A Kiro stand-in is free and keeps every turn."""
    try:
        own = max(0, min(100, int(settings.get("claude_own_share") if settings.get("claude_own_share") not in (None, "") else 100)))
        leave = max(0, min(100, int(settings.get("claude_kimi_share") or 0)))
    except ValueError:
        return False
    if own <= 0:
        return False
    if leave <= 0 or own >= leave:
        return True
    # own out of every `leave` leaving requests, exactly (10 of 80 is 12.5 %, not a rounded 12 %)
    if affinity is not None:
        return int.from_bytes(hashlib.sha256(affinity + b"own").digest()[:8], "big") % leave < own
    _own_balance["acc"] += own
    if _own_balance["acc"] >= leave:
        _own_balance["acc"] -= leave
        return True
    return False


def kimi_web_turn(settings, affinity=None) -> bool:
    """Weighted round-robin inside the Kimi share: `claude_kimi_web_share` % go to Kimi Web."""
    try:
        share = max(0, min(100, int(settings.get("claude_kimi_web_share") or 0)))
    except ValueError:
        share = 0
    if share <= 0:
        return False
    if affinity is not None:
        return _in_share(affinity, "kimi_web", share)
    _kimi_web_balance["acc"] += share
    if _kimi_web_balance["acc"] >= 100:
        _kimi_web_balance["acc"] -= 100
        return True
    return False


def own_standin_prefixes(settings) -> tuple[str, ...]:
    """OR providers that serve the very same Claude model (`claude_own_standin_prefixes`)."""
    raw = (settings or {}).get("claude_own_standin_prefixes")
    raw = "kiro/" if raw is None else raw
    return tuple(p.strip() for p in str(raw).split(",") if p.strip())


def kiro_row(db, model, prefixes: tuple[str, ...] = ("kiro/",)):
    """The Claude row's own `-zaxira` stand-in when another provider serves the same Claude model
    (owner's call 2026-12-01: Claude 4.5 takes Kiro instead of Kimi; 2026-12-06: the szsz.me key
    serves Opus/Sonnet 5.x, used until its balance runs out), else None."""
    fallback = (model or {}).get("fallback_to") or ""
    if not fallback.endswith("-zaxira") or not prefixes:
        return None
    row = db.one("SELECT * FROM models WHERE id=? AND enabled=1 AND provider='omni'", (fallback,))
    return row if row and str(row["upstream_name"] or "").startswith(prefixes) else None


# Sources that refuse a request carrying `tools` ("Kimi Web does not support OpenAI function tools",
# measured 2026-12-26): their 400 would reach the client as the final answer.
NO_TOOLS_UPSTREAMS = ("kimi-web/",)


def tool_stand_in(db, row_id: str | None, tools: bool) -> str | None:
    """The backup row to try: `row_id` itself, or for a request with tools the first row down its
    `fallback_to` chain whose source can call them (None when there is none)."""
    seen = set()
    while tools and row_id and row_id not in seen:
        row = db.one("SELECT upstream_name, fallback_to FROM models WHERE id=? AND enabled=1", (row_id,))
        if not row or not str(row["upstream_name"] or "").startswith(NO_TOOLS_UPSTREAMS):
            return row_id
        seen.add(row_id)
        row_id = row["fallback_to"]
    return None if row_id in seen else row_id


async def claude_kimi_target(db, settings, model, tools: bool = False, *,
                            affinity=None, available=None, healthy=None) -> tuple[dict, str] | None:
    """(stand-in row, reason) when this Claude request leaves the subscription: it reached its
    hourly cap ("claude_limit") or it is the stand-in's round-robin turn ("kiro_share" /
    "own_share" / "kimi_share"); else None. The stand-in is the model's own row on another provider
    of the same model (`claude_own_standin_prefixes`) while it is healthy, else Kimi. A failure
    there goes back to the Claude row (gateway sets fallback_to). `healthy` keeps a stand-in that
    is sitting out its failures (route_ready) out even over the hourly cap."""
    name = (settings.get("claude_kimi_model") or "").strip()
    if not name or not claude_family(model) or not on_subscription(model) or not omni_ready(settings):
        return None
    try:
        cap = max(0, int(settings.get("claude_real_hourly_cap") or 0))
    except ValueError:
        cap = 0
    if cap and await run_in_threadpool(claude_real_last_hour, db) >= cap:
        reason = "claude_limit"
        available = None
    elif claude_kimi_turn(settings, affinity):
        reason = "share"
    else:
        return None

    def fits(row) -> bool:
        return bool(row) and (available is None or available(row)) and (healthy is None or healthy(row))
    row = await run_in_threadpool(kiro_row, db, model, own_standin_prefixes(settings))
    kiro = bool(row) and str(row["upstream_name"]).startswith("kiro/")
    if fits(row) and (kiro or own_turn(settings, affinity)):
        return dict(row), ("kiro_share" if kiro else "own_share") if reason == "share" else reason
    web = (settings.get("claude_kimi_web_model") or "").strip()
    # Kimi Web cannot call tools; a second lane that can (2026-12-06: MiniMax M3.1-Flash) takes
    # agent turns too when `claude_kimi_web_tools` is "1".
    web_tools = str(settings.get("claude_kimi_web_tools") or "0").strip() == "1"
    if web and (not tools or web_tools) and kimi_web_turn(settings, affinity):
        row = await run_in_threadpool(db.one, "SELECT * FROM models WHERE id=? AND enabled=1 AND provider='omni'", (web,))
        if fits(row):
            return dict(row), "kimi_web_share" if reason == "share" else reason
    row = await run_in_threadpool(db.one, "SELECT * FROM models WHERE id=? AND enabled=1 AND provider='omni'", (name,))
    if fits(row):
        return dict(row), "kimi_share" if reason == "share" else reason
    return None


_image_balance = {"acc": 0}


def _image_row_name(settings) -> str:
    return (settings.get("omni_image_model") or "").strip()


def image_eligible(model) -> bool:
    """A 1K browser picture. Image Pro (2K, upscaled by the cluster) stays on the cluster:
    OR's image model draws about 1024 px and would hand back less than was paid for."""
    return (model.get("provider") == "cluster"
            and str(model.get("upstream_name") or "") != catalog.IMAGE_PRO_UPSTREAM
            and str(model.get("upstream_name") or "") not in catalog.VIDEO_UPSTREAMS)


async def _image_row(db, settings) -> dict | None:
    name = _image_row_name(settings)
    if not name or not omni_ready(settings):
        return None
    row = await run_in_threadpool(db.one, "SELECT * FROM models WHERE id=? AND enabled=1 AND provider='omni'", (name,))
    return dict(row) if row else None


async def omni_image_target(state, db, settings, model) -> tuple[dict, str] | None:
    """(OR's picture row, reason) when this browser picture should be drawn by OR:
    its turn by `omni_image_share` ("balance"), or no free tab for the model ("capacity")."""
    if not image_eligible(model):
        return None
    row = await _image_row(db, settings)
    if not row:
        return None
    try:
        share = max(0, min(100, int(settings.get("omni_image_share") or 0)))
    except ValueError:
        share = 0
    if share > 0:
        _image_balance["acc"] += share
        if _image_balance["acc"] >= 100:
            _image_balance["acc"] -= 100
            return row, "balance"
    free = await free_tabs(state, settings)
    upstream = str(model.get("upstream_name") or "").lower()
    if free is not None and free.get(upstream, 1) <= 0:
        return row, "capacity"
    return None


def image_pro(model) -> bool:
    """Image Pro: the cluster draws and doubles the picture (2K)."""
    return (model or {}).get("provider") == "cluster" and str((model or {}).get("upstream_name") or "") == catalog.IMAGE_PRO_UPSTREAM


def omni_image_stand_in(db, model) -> str | None:
    """OR's picture row for a browser picture that failed. Image Pro too (owner's call 2026-12-08:
    27% of its requests failed with nothing behind them); gateway._execute then asks OR for 2K and
    doubles an edit, so the backup still delivers what was paid for (app/image_upscale.py)."""
    if not (image_eligible(model or {}) or image_pro(model) or image_free.is_model(model or {"provider": "", "upstream_name": ""})):
        return None
    s = db.get_settings()
    name = _image_row_name(s)
    if name and omni_ready(s) and db.one("SELECT 1 FROM models WHERE id=? AND enabled=1 AND provider='omni'", (name,)):
        return name
    return None


TASHKENT = timezone(timedelta(hours=5))


def media_first(settings) -> bool:
    """The subscription behind OR draws before the usual sources until `omni_media_first_until` (owner's call
    2026-12-29: the subscription is paid to that day). A date that cannot be read means a backup only."""
    try:
        until = datetime.strptime(str(settings.get("omni_media_first_until") or "").strip(), "%Y-%m-%d")
    except ValueError:
        return False
    return time.time() < until.replace(tzinfo=TASHKENT).timestamp()


async def image_first(state, db, settings, model, endpoint: str) -> dict | None:
    """The subscription's row when it is to draw this new picture of the platform's own picture models first."""
    if endpoint != "images/generations" or not (image_pro(model) or image_free.is_model(model)):
        return None
    name = (settings.get("omni_image_backup") or "").strip()
    if not name or not media_first(settings) or not omni_ready(settings):
        return None
    row = await run_in_threadpool(db.one, "SELECT * FROM models WHERE id=? AND enabled=1 AND provider='omni'", (name,))
    return dict(row) if row and route_ready(state, dict(row)) else None


def image_backups(db, model, endpoint: str) -> list[str]:
    """What draws a new picture of `model` after its own source and one stand-in, in order: OR's two rows (the
    second is the owner's subscription, 2026-12-29), then the free-allowance model for Image Pro and Image Pro
    for that model (2026-12-24). The caller skips what it tried. Edits have none: these only draw new pictures."""
    if endpoint != "images/generations":
        return []
    s = db.get_settings()
    if image_pro(model):
        provider, upstream = ("external", catalog.FREE_IMAGE_UPSTREAM) if image_free.ready(s) else (None, None)
    elif model and image_free.is_model(model):
        provider, upstream = "cluster", catalog.IMAGE_PRO_UPSTREAM
    else:
        return []
    rows = []
    for name in (_image_row_name(s), (s.get("omni_image_backup") or "").strip()) if omni_ready(s) else ():
        rows.append(name and db.scalar("SELECT id FROM models WHERE id=? AND enabled=1 AND provider='omni'", (name,)))
    if provider:
        rows.append(db.scalar("SELECT id FROM models WHERE provider=? AND upstream_name=? AND enabled=1 ORDER BY id LIMIT 1",
                              (provider, upstream)))
    return [r for r in rows if r]


def cover_state(settings) -> dict:
    """What still answers when a tier fails: OmniRoute covers browser models (fallback/stand-in)
    whenever it is configured, and local models only with `omni_cover_local` = 1."""
    omni = omni_ready(settings) and bool((settings.get("omni_spill_model") or "").strip())
    return {"browser": omni, "local": omni and str(settings.get("omni_cover_local", "1")).strip() == "1"}


def omni_covers_local(db, model) -> str | None:
    """OmniRoute's row for a local model whose GPU host failed (owner's call 2026-11-28).

    Local models are "private": their text never leaves our hardware, so the usual fallback rule
    (routing.compatible) refuses every third-party stand-in. The owner chose availability over that
    for outages of the GPU box: with `omni_cover_local` = 1 the request is answered by OmniRoute
    instead of failing. The response says so (X-Fallback-Model, X-SF-Data-Processing: third_party).
    """
    if (model or {}).get("provider") != "local":
        return None
    if str(db.get_settings().get("omni_cover_local", "1")).strip() != "1":
        return None
    return omni_stand_in(db, model)


def has_prepaid_reserve(db) -> bool:
    rows = db.all("SELECT id, listed, provider, upstream_name FROM models WHERE enabled=1 AND provider='external'")
    return any(catalog.internal_reserve(row) and row["upstream_name"] not in catalog.EXT_MEDIA_UPSTREAMS
               for row in rows)


def last_resort_allowed(db, row, asked_for: str) -> bool:
    """Whether a fallback may land on `row` now.

    Every source may take a fallback at once, except the last-resort one (provider "external"):
    its plan has little credit (owner's call 2026-11-29), so it answers only while the model
    asked for keeps failing: `last_resort_failures` failed requests (busy, 429, 5xx) of that
    model or its `-zaxira` within `last_resort_window` seconds. The current request's own
    failed attempt is already logged, so it counts."""
    if (row or {}).get("provider") != "external" or row["upstream_name"] == catalog.FREE_IMAGE_UPSTREAM:
        return True
    s = db.get_settings()
    try:
        need = max(1, int(s.get("last_resort_failures") or 3))
        window = max(30, int(s.get("last_resort_window") or 300))
    except ValueError:
        need, window = 3, 300
    # Requests, not attempts: one request may fail twice (the model, then its -zaxira), and
    # both attempts carry the asked-for model's name and the same id up to the hop suffix.
    n = db.one("""SELECT COUNT(DISTINCT SUBSTR(request_id, 1, 28)) AS n FROM usage_logs
                  WHERE model IN (?, ?) AND created_at >= ? AND category = 'platform'
                  AND (status_code = 429 OR status_code >= 500)
                  AND attribution::jsonb->>'provider' IN ('local', 'cluster', 'pool', 'omni')""",
               (asked_for, f"{asked_for}-zaxira", int(time.time()) - window))
    return bool(n) and n["n"] >= need


def omni_stand_in(db, model) -> str | None:
    """OmniRoute's hidden row for a request that failed and has no fallback of its own."""
    if (model or {}).get("provider") == "omni":
        return None
    s = db.get_settings()
    name = (s.get("omni_spill_model") or "").strip()
    if not name or not omni_ready(s) or name in ((model or {}).get("id"), _image_row_name(s), s.get("omni_image_backup")):
        return None
    row = db.one("SELECT id FROM models WHERE id=? AND enabled=1 AND provider='omni'", (name,))
    return row["id"] if row else None
