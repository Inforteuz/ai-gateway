"""/portal/*: account, keys, usage, top-up requests, public pricing and status for users."""
from __future__ import annotations

import logging
import time
from typing import Literal
from datetime import datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import attribution, security
from .usage_analytics import cache_sums, writing_speed
from .billing import MICRO, free_quota, month_start_ts, TASHKENT
from . import capacity, catalog, model_gate, model_probe, monitor, oauth, paybot, topup_telegram, topups
from .common import MAX_HOPS, ApiError, FALLBACK_SUFFIX, csrf_guard, get_db, optional_user, require_user
from .failures import CATEGORY_LABELS, error_label
from .db import Database, now

router = APIRouter(prefix="/portal", dependencies=[Depends(csrf_guard)], tags=["account"])

MAX_ACTIVE_KEYS = 20
log = logging.getLogger("gateway.account")


def page_args(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, 100)), max(0, offset)


# --- public data ---------------------------------------------------------------------------------------------
# When old model IDs were migrated to new names, their measurement history
# stayed under the old names. Map them to the new name so the speed figure is
# real; otherwise the page shows "no data".
_LEGACY_NAMES: dict[str, tuple[str, ...]] = {}


# Speed is computed over this many most recent SUCCESSFUL requests.
# A request count, not a time window: once the system is fixed, new
# measurements quickly push out the old ones and the figure converges to
# reality. With a time window an old faulty period lingered for a long time.
SPEED_SAMPLE_SIZE = 20
# With fewer measurements than this no number is shown: a figure derived
# from 1-2 requests is misleading.
MIN_SPEED_SAMPLES = 5
MIN_MEDIA_SAMPLES = 1   # media is rare and slow: one real measurement beats a dash (owner, 2026-11-28)
SPEED_TREND = 0.15


def _median(values: list) -> float:
    times = sorted(values)
    mid = len(times) // 2
    return times[mid] if len(times) % 2 else (times[mid - 1] + times[mid]) / 2


def _real_speed(db: Database) -> dict[str, dict]:
    """REAL speed per model: the median of the most recent requests.

    Why the median and not the mean: a single long timeout (e.g. 116 seconds)
    inflates the mean several times and even a fast model looks slow. The
    median is robust to such outliers, so it better answers "how long does it
    usually take".

    No estimated numbers are used: without enough measurements the field is
    not returned and the page shows nothing.
    """
    out: dict[str, dict] = {}
    # EVERY model in the database is computed (not only those in _LEGACY_NAMES);
    # legacy names are counted under the new one.
    model_rows = db.all("SELECT id, provider, upstream_name FROM models")
    groups = {r["id"]: (r["id"], *_LEGACY_NAMES.get(r["id"], ())) for r in model_rows}
    # Video clips and Image Pro pictures are few and slow (a clip is ~70 s): two measurements
    # already say more than a dash, and a text model's sample size would hide them for weeks.
    media = {r["id"] for r in model_rows if (r["provider"] == "cluster"
             and (r["upstream_name"] in catalog.VIDEO_UPSTREAMS or r["upstream_name"] == catalog.IMAGE_PRO_UPSTREAM))
             or (r["provider"] == "external" and r["upstream_name"] in catalog.EXT_MEDIA_UPSTREAMS)}
    for new, olds in _LEGACY_NAMES.items():
        groups.setdefault(new, (new, *olds))
    for new, names in groups.items():
        placeholders = ",".join("?" for _ in names)
        # A text model's speed is its chat answers: pictures drawn by the same model (minutes on a
        # busy tab) used to be averaged in and made the text figure look several times slower.
        kind = "endpoint LIKE 'images/%'" if new in media else "endpoint NOT LIKE 'images/%'"
        rows = db.all(
            f"SELECT status_code, latency_ms FROM usage_logs"
            f" WHERE model IN ({placeholders}) AND latency_ms IS NOT NULL AND {kind}"
            f" ORDER BY id DESC LIMIT ?", (*names, SPEED_SAMPLE_SIZE * 6))
        recent = list(rows)
        ok_all = [r["latency_ms"] for r in recent if r["status_code"] == 200]
        ok_latencies = ok_all[:SPEED_SAMPLE_SIZE]
        if len(ok_latencies) < (MIN_MEDIA_SAMPLES if new in media else MIN_SPEED_SAMPLES):
            continue
        median = _median(ok_latencies)
        total = len(recent[:SPEED_SAMPLE_SIZE])
        # Trend: the latest window against the one before it. Within +-15% it is
        # "steady" (request sizes vary, so smaller swings are noise).
        previous = ok_all[SPEED_SAMPLE_SIZE:SPEED_SAMPLE_SIZE * 2]
        before = _median(previous) if len(previous) >= MIN_SPEED_SAMPLES else None
        trend = None
        if before:
            trend = "slower" if median > before * (1 + SPEED_TREND) else "faster" if median < before * (1 - SPEED_TREND) else "steady"
        out[new] = {
            "typical_latency_ms": round(median),
            "previous_latency_ms": round(before) if before else None,
            "trend": trend,
            "success_rate": round(len(ok_latencies) / total, 3) if total else None,
            "samples": len(ok_latencies),
        }
    # Video clips are async jobs: their real duration (queued -> file ready) and outcome live in
    # video_jobs, not in a request latency, so the catalog showed a dash for every video model.
    for r in model_rows:
        if not ((r["provider"] == "cluster" and r["upstream_name"] in catalog.VIDEO_UPSTREAMS)
                or (r["provider"] == "external" and r["upstream_name"] in catalog.EXT_VIDEO_UPSTREAMS)):
            continue
        jobs = db.all("SELECT status, created_at, completed_at FROM video_jobs WHERE (public_model=? OR model=?)"
                      " AND status IN ('completed','failed') AND completed_at IS NOT NULL ORDER BY seq DESC LIMIT ?",
                      (r["id"], r["id"], SPEED_SAMPLE_SIZE))
        done = [(j["completed_at"] - j["created_at"]) * 1000 for j in jobs if j["status"] == "completed"]
        if len(done) < MIN_MEDIA_SAMPLES:
            continue
        out[r["id"]] = {"typical_latency_ms": round(_median(done)), "previous_latency_ms": None, "trend": None,
                        "success_rate": round(len(done) / len(jobs), 3), "samples": len(done)}
    # A model with too few real requests (new, or quiet) shows the hourly check instead, marked
    # as such: a dash told clients nothing about a model that answers in two seconds.
    # Pictures and clips get the same fallback from a one-off check (a real generation, recorded
    # by hand: a scheduled one would spend credit every hour).
    for r in model_rows:
        if r["id"] not in out and (r["provider"] == "omni" or r["id"] in media or catalog.forced_variant(r["id"])
                                   or (r["provider"] == "cluster" and r["upstream_name"] in catalog.VIDEO_UPSTREAMS)
                                   or (r["provider"] == "external" and r["upstream_name"] in catalog.EXT_VIDEO_UPSTREAMS)):
            checked = model_probe.speed(db, r["id"])
            if checked:
                out[r["id"]] = checked
    return out


@router.get("/benchmark")
def benchmark_results(db: Database = Depends(get_db)):
    """Model results on our own benchmark.

    The numbers are measured on our tasks, through our gateway, i.e. the
    result a user actually gets. Figures copied from external sources are not
    used: they were measured under different conditions and do not reflect
    our result.
    """
    try:
        # Only models in the catalog are shown. If a delisted model's result
        # lingered, users would be misled by a model that is not on sale
        # (and usually weak).
        rows = db.all(
            "SELECT b.model, b.kategoriya, b.jami, b.togri, b.o_rtacha_ms, b.yangilandi"
            " FROM benchmark_results b"
            " JOIN models m ON m.id = b.model AND m.enabled = 1 AND m.listed = 1"
            " ORDER BY b.model, b.kategoriya")
    except Exception:
        return {"items": [], "categories": [], "updated_at": None}

    models: dict[str, dict] = {}
    categories: list[str] = []
    updated = 0
    for r in rows:
        if catalog.reserved_id(r["model"]):
            continue
        m = models.setdefault(r["model"], {"id": r["model"], "scores": {},
                                           "total": 0, "correct": 0})
        ratio = round(r["togri"] / r["jami"], 3) if r["jami"] else 0
        m["scores"][r["kategoriya"]] = {
            "correct": r["togri"], "total": r["jami"], "ratio": ratio,
            "avg_ms": r["o_rtacha_ms"],
        }
        m["total"] += r["jami"]
        m["correct"] += r["togri"]
        if r["kategoriya"] not in categories:
            categories.append(r["kategoriya"])
        updated = max(updated, r["yangilandi"] or 0)

    # Attach the visible model names
    names = {x["id"]: x["display_name"]
             for x in db.all("SELECT id, display_name FROM models")}
    items = []
    for m in models.values():
        m["display_name"] = names.get(m["id"], m["id"])
        m["ratio"] = round(m["correct"] / m["total"], 3) if m["total"] else 0
        items.append(m)
    items.sort(key=lambda x: -x["ratio"])

    return {"items": items, "categories": sorted(categories),
            "updated_at": updated or None}


@router.get("/models")
def public_models(request: Request, db: Database = Depends(get_db)):
    rows = sorted(db.all("SELECT * FROM models WHERE enabled=1 AND listed=1"), key=lambda r: catalog.display_order(r["id"]))
    s = db.get_settings()
    speeds = _real_speed(db)
    local_outage_cover = capacity.cover_state(s)["local"]
    maintenance = frozenset(x.strip() for x in (s.get("maintenance_models") or "").split(",") if x.strip())
    health = catalog.health_map(db, (getattr(request.app.state, "health", None) or {}).get("state"))
    unavailable = model_gate.states(db, rows, s)
    items = []
    for r in rows:
        if catalog.internal_reserve(r):
            continue
        m = catalog.public_model(r, int(s["max_max_tokens"]), maintenance, health, local_outage_cover=local_outage_cover,
                                 unavailable=unavailable)
        measured = speeds.get(m["id"])
        if measured:
            m["measured"] = measured
        items.append(m)
    return {"free_mode": s.get("free_mode") == "1", "items": items,
            "limits": {"default_rpm": int(s["default_rpm"]), "default_max_tokens": int(s["default_max_tokens"]),
                       "max_max_tokens": int(s["max_max_tokens"]),
                       # Requests one key may have in flight at once (the docs page quoted a stale "3")
                       "per_key_concurrent": request.app.state.config.per_key_concurrent,
                       # Daily limit of the free model for accounts without a deposit (0 = unlimited)
                       "free_daily_tokens": int(s.get("free_daily_token_limit") or 0),
                       "free_daily_models": [x.strip() for x in (s.get("free_daily_limit_models") or "").split(",") if x.strip()]},
            # The landing page reads the referral terms from settings; the number is never hard-coded
            "referral": {"enabled": s.get("referral_enabled") == "1",
                         "percent": float(s.get("referral_percent") or 0)}}


def model_out(r) -> dict:
    return catalog.public_model(r, 0) | {
        "upstream_name": r["upstream_name"], "provider": r["provider"], "refine": bool(r["refine"]),
        "listed": bool(r["listed"]), "default_reasoning": r["default_reasoning"],
        "fallback_price_from": r["fallback_price_from"], "allow_thinking": bool(r["allow_thinking"]),
        "ref_price_in_usd": catalog.column(r, "ref_price_in_usd", 0),
        "ref_price_out_usd": catalog.column(r, "ref_price_out_usd", 0),
    }


async def upstream_online(request: Request) -> bool:
    """Is the model server responding? (monitoring state; probes immediately if stale)"""
    return (await monitor.current(request.app))["state"] == "up"


PUBLIC_LEVEL_TEXT = {"up": "Ishlayapti", "degraded": "Ayrim modellar zaxira rejimida ishlayapti", "down": "Model xizmati javob bermayapti"}


@router.get("/status")
async def status(request: Request, db: Database = Depends(get_db)):
    h = await monitor.current(request.app)
    t = now()
    from . import cluster_watch
    level = (await run_in_threadpool(cluster_watch.public_status, db, h["state"]))["level"]
    online = level != "down"
    return {"model_online": online, "state": level, "label": PUBLIC_LEVEL_TEXT[level],
            "since": h.get("since") or None, "uptime_30d": monitor.uptime_pct(db, max(t - 30 * 86400, monitor.public_since(db))),
            "models": [r["id"] for r in db.all("SELECT id FROM models WHERE enabled=1 AND listed=1")
                       if not catalog.reserved_id(r["id"])]}


@router.get("/samples")
def samples(db: Database = Depends(get_db)):
    rows = db.all("SELECT * FROM samples ORDER BY position")
    return {"generated_at": max((r["created_at"] for r in rows), default=None), "items": [{
        "category": r["category"], "prompt": r["prompt"],
        "fast": {"model": r["fast_model"], "answer": r["fast_answer"], "ms": r["fast_ms"]},
        "pro": {"model": r["pro_model"], "answer": r["pro_answer"], "ms": r["pro_ms"], "verified": bool(r["pro_verified"])},
    } for r in rows]}


# --- account ---------------------------------------------------------------------------------------------------
class CurrencyIn(BaseModel):
    currency: Literal["uzs", "usd"]


@router.put("/account/currency")
def set_currency(body: CurrencyIn, user=Depends(require_user), db: Database = Depends(get_db)):
    """The display currency the console opens in, on every device. A view only: balances,
    the ledger and payments stay in so'm."""
    with db.tx() as c:
        c.execute("UPDATE users SET currency=? WHERE id=?", (body.currency, user["id"]))
    return {"currency": body.currency}


@router.get("/account/summary")
def summary(user=Depends(require_user), db: Database = Depends(get_db)):
    w = db.one("SELECT balance, held FROM wallets WHERE user_id=?", (user["id"],))
    ms = month_start_ts()
    month = db.one(
        """SELECT COUNT(*) n, COALESCE(SUM(cost),0) cost, COALESCE(SUM(prompt_tokens+completion_tokens),0) tokens
           FROM usage_logs WHERE user_id=? AND created_at>=?""", (user["id"], ms))
    today_start = int(datetime.now(TASHKENT).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    today = db.one("SELECT COUNT(*) n, COALESCE(SUM(cost),0) cost FROM usage_logs WHERE user_id=? AND created_at>=?",
                   (user["id"], today_start))
    settings = db.get_settings()
    quota = free_quota(db, user_id=user["id"], settings=settings)
    return {
        "balance": w["balance"] if w else 0,
        "held": w["held"] if w else 0,
        "month": {"requests": month["n"], "cost": month["cost"], "tokens": month["tokens"]},
        "today": {"requests": today["n"], "cost": today["cost"]},
        "active_keys": db.scalar("SELECT COUNT(*) FROM api_keys WHERE user_id=? AND status='active' AND kind='api'", (user["id"],)),
        "pending_topups": db.scalar("SELECT COUNT(*) FROM topup_requests WHERE user_id=? AND status='pending'", (user["id"],)),
        # Payment goes through the bot only; the card details (payment_info) are never sent to the browser.
        "paybot": {"enabled": topup_telegram.enabled(settings), "linked": bool(user_tg(db, user["id"]))},
        "min_topup": db.setting_int("min_topup_micro"),
        # Account without a deposit: today's free-model usage and limit (null = no limit)
        "free_daily": quota.out() if quota else None,
    }


# --- API keys --------------------------------------------------------------------------------------------------
REASONING_PATTERN = "^(inherit|none|low|medium|high|model)$"


def reasoning_db(value: str | None) -> str | None:
    """API value -> database value ('inherit' = follow the global setting = NULL)."""
    return None if value in (None, "inherit") else value


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    monthly_limit: int | None = Field(default=None, ge=0, description="micro-sum; empty = unlimited")
    reasoning_effort: str = Field(default="inherit", pattern=REASONING_PATTERN)


class KeyPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    monthly_limit: int | None = Field(default=None, ge=0)
    clear_monthly_limit: bool = False
    reasoning_effort: str | None = Field(default=None, pattern=REASONING_PATTERN)


def key_out(r, spent: int = 0) -> dict:
    return {
        "id": r["id"], "name": r["name"], "prefix": r["prefix"], "last4": r["last4"], "status": r["status"],
        "rpm_limit": r["rpm_limit"], "monthly_limit": r["monthly_limit"], "free": bool(r["free"]),
        "reasoning_effort": r["reasoning_effort"] or "inherit",
        "created_at": r["created_at"], "last_used_at": r["last_used_at"], "revoked_at": r["revoked_at"],
        "month_spent": spent,
    }


def keys_with_spend(db: Database, where: str, args: tuple) -> list[dict]:
    ms = month_start_ts()
    rows = db.all(f"SELECT * FROM api_keys WHERE {where} ORDER BY status, id DESC", args)
    spent = {r["key_id"]: r["s"] for r in db.all(
        "SELECT key_id, SUM(cost) s FROM usage_logs WHERE created_at>=? AND key_id IS NOT NULL GROUP BY key_id", (ms,))}
    return [key_out(r, spent.get(r["id"], 0)) for r in rows]


@router.get("/keys")
def list_keys(user=Depends(require_user), db: Database = Depends(get_db)):
    return {"items": keys_with_spend(db, "user_id=? AND kind='api'", (user["id"],))}


@router.post("/keys")
def create_key(body: KeyIn, request: Request, db: Database = Depends(get_db)):
    raw, prefix, last4, digest = security.new_api_key()
    with db.tx() as c:
        user = optional_user(request, db)
        if user is None:
            raise ApiError(401, "not_authenticated", "Tizimga kiring.", "authentication_error")
        if db.scalar("SELECT COUNT(*) FROM api_keys WHERE user_id=? AND status='active' AND kind='api'",
                     (user["id"],)) >= MAX_ACTIVE_KEYS:
            raise ApiError(400, "too_many_keys", f"Faol kalitlar soni {MAX_ACTIVE_KEYS} tadan oshmasligi kerak.")
        cur = c.execute(
            """INSERT INTO api_keys(user_id, name, prefix, last4, key_hash, secret_enc, monthly_limit,
                                    reasoning_effort, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (user["id"], body.name.strip(), prefix, last4, digest, security.encrypt_secret(raw),
             body.monthly_limit, reasoning_db(body.reasoning_effort), now()),
        )
    row = db.one("SELECT * FROM api_keys WHERE id=?", (cur.lastrowid,))
    return {"key": raw, "item": key_out(row)}  # the full key is shown only in this response


def _own_key(db: Database, key_id: int, user_id: int):
    row = db.one("SELECT * FROM api_keys WHERE id=? AND user_id=? AND kind='api'", (key_id, user_id))
    if row is None:
        raise ApiError(404, "key_not_found", "Kalit topilmadi.")
    return row


@router.patch("/keys/{key_id}")
def patch_key(key_id: int, body: KeyPatch, user=Depends(require_user), db: Database = Depends(get_db)):
    row = _own_key(db, key_id, user["id"])
    name = body.name.strip() if body.name else row["name"]
    limit = None if body.clear_monthly_limit else (body.monthly_limit if body.monthly_limit is not None else row["monthly_limit"])
    effort = row["reasoning_effort"] if body.reasoning_effort is None else reasoning_db(body.reasoning_effort)
    with db.tx() as c:
        c.execute("UPDATE api_keys SET name=?, monthly_limit=?, reasoning_effort=? WHERE id=?", (name, limit, effort, key_id))
    return {"item": key_out(db.one("SELECT * FROM api_keys WHERE id=?", (key_id,)))}


@router.get("/keys/{key_id}/reveal")
def reveal_key(key_id: int, request: Request, user=Depends(require_user), db: Database = Depends(get_db)):
    """The owner's own key in full, so they can copy it again.

    Only ever the caller's own key (`_own_key` filters by user_id). Returns null for
    keys made before this existed, and when SF_KEY_SECRET is not configured — the
    caller shows "revoke it and make a new one" in that case.
    """
    ok, retry = request.app.state.rpm.allow(("key-reveal", user["id"]), MAX_ACTIVE_KEYS)
    if not ok:
        raise ApiError(429, "rate_limit_exceeded", "Juda ko'p urinish. Keyinroq qayta urinib ko'ring.",
                       "rate_limit_error", {"Retry-After": str(retry)})
    row = _own_key(db, key_id, user["id"])
    if row["status"] != "active":
        raise ApiError(404, "key_not_found", "Kalit topilmadi.")
    key = security.decrypt_secret(row["secret_enc"])
    log.info("api key reveal user_id=%s key_id=%s returned=%s", user["id"], key_id, bool(key))
    return {"key": key}


@router.post("/keys/{key_id}/revoke")
def revoke_key(key_id: int, user=Depends(require_user), db: Database = Depends(get_db)):
    _own_key(db, key_id, user["id"])
    with db.tx() as c:
        c.execute("UPDATE api_keys SET status='revoked', revoked_at=? WHERE id=? AND status='active'", (now(), key_id))
    return {"ok": True}


# --- usage and ledger history ----------------------------------------------------------------------------------
def fallback_models(db: Database, user_id: int | None, rows) -> dict[str, str]:
    """For each failed row, the model that answered on its behalf (if any). `user_id` None: any user (admin).

    A request whose model was down is retried on its stand-in, and the retry is
    logged under the same id plus `FALLBACK_SUFFIX`. Without this lookup the list
    shows a bare red failure and, further down, an unrelated-looking success —
    so five answered requests read as five errors (seen 2026-10-25 01:25, where
    all five `sable-4.0` queue rejections were served by `sable-3.5`).
    """
    ids = [r["request_id"] for r in rows if r["status_code"] >= 400 and r["request_id"]]
    if not ids:
        return {}
    # Up to MAX_HOPS (gateway: stand-in, then the stand-in's own fallbacks).
    # Several attempts of one request may have failed: each is tied to the same answer.
    origin: dict[str, list[str]] = {}
    for i in ids:
        for hops in range(1, MAX_HOPS + 1):
            origin.setdefault(i + FALLBACK_SUFFIX * hops, []).append(i)
    marks = ",".join("?" for _ in origin)
    found = db.all(
        f"""SELECT request_id, model FROM usage_logs
            WHERE {"" if user_id is None else "user_id=? AND "}status_code=200 AND request_id IN ({marks})""",
        [*([] if user_id is None else [user_id]), *origin])
    return {i: r["model"] for r in found for i in origin[r["request_id"]]}


# Internal layer of the source that answered (admin only; owner's names, 2026-11-28).
TIER_OF_PROVIDER = {"local": "T1", "cluster": "T2", "omni": "T3", "pool": "T3", "canned": "T0", "external": "EXT"}
# What a client may see of a request's attribution: its own labels and timings. Which internal
# source answered (provider, hidden stand-in rows, load-sharing reasons) never leaves the admin view.
_CLIENT_ATTRIBUTION = ("client", "project", "purpose", "called_tools", "requested_tools", "queue_ms",
                       "cache_hit", "tool_protocol", "reasoning_tokens", "first_output_ms",
                       "prompt_cache_read_tokens", "prompt_cache_write_tokens")
_CLIENT_FALLBACK_REASONS = ("upstream_failure", "provider_capacity")


_CLIENT_SIZE_REASONS = ("input_size", "tool_speed", "local_speed")


def public_model_ids(db) -> set[str]:
    return {r["id"] for r in db.all("SELECT id FROM models WHERE listed=1") if not catalog.reserved_id(r["id"])}


def _client_attribution(meta: dict, public: set[str]) -> dict:
    out = {k: meta[k] for k in _CLIENT_ATTRIBUTION if k in meta}
    routed, reason = meta.get("route_model"), meta.get("route_reason")
    if routed and routed in public:
        # Another catalog model answered (size routing, a catalog fallback): that name is public
        out["route_model"] = routed
        out["route_reason"] = reason if reason in _CLIENT_SIZE_REASONS else "fallback"
    elif reason in _CLIENT_FALLBACK_REASONS:
        out["route_reason"] = "fallback"        # a hidden stand-in answered: said, not named
    return out


def usage_out(r, retried_on: dict[str, str] | None = None, admin: bool = False,
              public: set[str] | None = None) -> dict:
    meta = attribution.unpack(r["attribution"]) if "attribution" in r.keys() else {}
    tier = TIER_OF_PROVIDER.get(str(meta.get("provider") or ""))
    return {
        # The answer the client actually got, when the first model was down.
        "retried_on": (retried_on or {}).get(r["request_id"]),
        "id": r["id"], "request_id": r["request_id"], "created_at": r["created_at"], "model": r["model"],
        "endpoint": r["endpoint"], "key_id": r["key_id"], "key_name": r["key_name"] if "key_name" in r.keys() else None,
        "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"], "cost": r["cost"],
        "status_code": r["status_code"], "stream": bool(r["stream"]), "estimated": bool(r["estimated"]) or meta.get("provider") == "cluster",
        "latency_ms": r["latency_ms"], "ttfb_ms": r["ttfb_ms"], "error": r["error"], "category": r["category"],
        "reasoning": r["reasoning"],
        "attribution": meta if admin else _client_attribution(meta, public or set()),
        **({"tier": tier} if admin else {}),
        "reason": error_label(r["error"], r["status_code"]) if r["category"] else None,
    }


@router.get("/usage")
def usage(user=Depends(require_user), db: Database = Depends(get_db), limit: int = 50, offset: int = 0,
          key_id: int | None = None, failed: bool = False, q: str = ""):
    limit, offset = page_args(limit, offset)
    where, args = ["u.user_id=?"], [user["id"]]
    if key_id is not None:
        where.append("u.key_id=?"); args.append(key_id)
    if failed:
        where.append("(u.status_code>=400 OR u.error IS NOT NULL)")
    if q.strip():
        # Only the client's own labels are searched, not the internal routing fields
        where.append("(u.request_id ILIKE ? OR u.model ILIKE ? OR u.attribution::json->>'client' ILIKE ?"
                     " OR u.attribution::json->>'project' ILIKE ? OR k.name ILIKE ?)")
        args.extend(["%" + q.strip()[:100] + "%"] * 5)
    w = " AND ".join(where)
    total = db.scalar(f"SELECT COUNT(*) FROM usage_logs u LEFT JOIN api_keys k ON k.id=u.key_id WHERE {w}", args)
    rows = db.all(
        f"""SELECT u.*, k.name AS key_name FROM usage_logs u LEFT JOIN api_keys k ON k.id=u.key_id
            WHERE {w} ORDER BY u.id DESC LIMIT ? OFFSET ?""", args + [limit, offset])
    retried = fallback_models(db, user["id"], rows)
    public = public_model_ids(db)
    return {"total": total, "items": [usage_out(r, retried, public=public) for r in rows]}


def daily_series(db: Database, where: str, args: list, days: int) -> list[dict]:
    days = max(1, min(days, 90))
    today = datetime.now(TASHKENT).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=days - 1)
    cache = cache_sums("CAST(attribution AS jsonb)")
    rows = db.all(
        f"""SELECT to_char(to_timestamp(created_at + 18000) AT TIME ZONE 'UTC', 'YYYY-MM-DD') d, COUNT(*) n, COALESCE(SUM(cost),0) cost,
                   COALESCE(SUM(prompt_tokens),0) pt, COALESCE(SUM(completion_tokens),0) ct, {cache}, {writing_speed()}
            FROM usage_logs WHERE created_at >= ? AND {where} GROUP BY d""", [int(start.timestamp())] + args)
    by_day = {r["d"]: r for r in rows}
    out = []
    for i in range(days):
        d = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        r = by_day.get(d)
        out.append({"date": d, "requests": r["n"] if r else 0, "cost": r["cost"] if r else 0,
                    "prompt_tokens": r["pt"] if r else 0, "completion_tokens": r["ct"] if r else 0,
                    "prompt_cache_read_tokens": r["prompt_cache_read_tokens"] if r else 0,
                    "prompt_cache_write_tokens": r["prompt_cache_write_tokens"] if r else 0,
                    "prompt_cache_measured_input_tokens": r["prompt_cache_measured_input_tokens"] if r else 0,
                    "prompt_cache_write_reports": r["prompt_cache_write_reports"] if r else 0,
                    "writing_speed": r["writing_speed"] if r else None})
    return out


@router.get("/usage/models")
def usage_by_model(days: int = 30, key_id: int | None = None, user=Depends(require_user), db: Database = Depends(get_db)):
    """The user's usage per model (requests, tokens, sum) over the last `days` days.

    Legacy model names (sf-fast etc.) are merged under their current name.
    """
    days = max(1, min(int(days or 30), 365))
    since = now() - days * 86400
    rows = db.all(
        "SELECT model, COUNT(*) AS requests,"
        " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens, COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
        " COALESCE(SUM(cost), 0) AS cost"
        " FROM usage_logs WHERE user_id=? AND created_at>=?" + (" AND key_id=?" if key_id is not None else "") + " GROUP BY model",
        [user["id"], since] + ([key_id] if key_id is not None else []))
    legacy = {old: new for new, olds in _LEGACY_NAMES.items() for old in olds}
    known = {r["id"] for r in db.all("SELECT id FROM models")}
    totals: dict[str, dict] = {}
    for r in rows:
        m = legacy.get(r["model"], r["model"])
        if m not in known:
            # Unknown name (a rejected client typo like "gpt-4") or an internal name: hidden
            # if there was no spend, otherwise added to "boshqa" ("other"); internal names never leak.
            if not (r["prompt_tokens"] or r["completion_tokens"] or r["cost"]):
                continue
            m = "boshqa"
        a = totals.setdefault(m, {"model": m, "requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0})
        for k in ("requests", "prompt_tokens", "completion_tokens", "cost"):
            a[k] += int(r[k] or 0)
    items = sorted(totals.values(), key=lambda x: (x["prompt_tokens"] + x["completion_tokens"], x["requests"]), reverse=True)
    return {"days": days, "items": items}


@router.get("/usage/daily")
def usage_daily(days: int = 30, key_id: int | None = None, user=Depends(require_user), db: Database = Depends(get_db)):
    return {"items": daily_series(db, "user_id=?" + (" AND key_id=?" if key_id is not None else ""),
                                  [user["id"]] + ([key_id] if key_id is not None else []), days)}


@router.get("/usage/analytics")
def usage_analytics(days: int = 30, key_id: int | None = None, user=Depends(require_user), db: Database = Depends(get_db)):
    from .usage_analytics import analytics
    return analytics(db, user_id=user["id"], key_id=key_id, days=days)


@router.get("/ledger")
def ledger(user=Depends(require_user), db: Database = Depends(get_db), limit: int = 50, offset: int = 0):
    limit, offset = page_args(limit, offset)
    total = db.scalar("SELECT COUNT(*) FROM ledger WHERE user_id=?", (user["id"],))
    rows = db.all("SELECT * FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT ? OFFSET ?", (user["id"], limit, offset))
    return {"total": total, "items": [
        {"id": r["id"], "kind": r["kind"], "amount": r["amount"], "balance_after": r["balance_after"],
         "note": r["note"], "created_at": r["created_at"], "usage_id": r["usage_id"]} for r in rows]}


# --- top-up requests ---------------------------------------------------------------------------------------------
class TopupIn(BaseModel):
    amount: int = Field(gt=0, description="micro-sum")
    note: str = Field(default="", max_length=300)


def topup_out(r) -> dict:
    return {"id": r["id"], "amount": r["amount"], "note": r["note"], "status": r["status"],
            "admin_note": r["admin_note"], "created_at": r["created_at"], "resolved_at": r["resolved_at"]}


@router.get("/topups")
def my_topups(user=Depends(require_user), db: Database = Depends(get_db)):
    rows = db.all("SELECT * FROM topup_requests WHERE user_id=? ORDER BY id DESC LIMIT 50", (user["id"],))
    return {"items": [topup_out(r) for r in rows]}


def user_tg(db: Database, user_id: int) -> str:
    return (db.scalar("SELECT telegram_id FROM users WHERE id=?", (user_id,)) or "").strip()


@router.post("/topups/bot-link")
async def paybot_link(request: Request, user=Depends(require_user)):
    """The Telegram link that opens the payment bot: one-time for an account without Telegram yet."""
    db: Database = request.app.state.db
    s = await run_in_threadpool(db.get_settings)
    if not topup_telegram.enabled(s):
        raise ApiError(400, "paybot_disabled", "To'lov boti hozircha o'chirilgan. Yordam bo'limiga yozing.")
    bot = (s.get("telegram_login_bot") or "").strip().lstrip("@") or await oauth.telegram_bot_username(request.app.state)
    if not bot:
        raise ApiError(503, "paybot_unavailable", "To'lov boti hozir javob bermayapti. Birozdan keyin urinib ko'ring.")
    start = await run_in_threadpool(paybot.make_link, db, user["id"])
    return {"url": f"https://t.me/{bot}?start={start}", "expires_in": None if start == "pay" else paybot.LINK_TTL}


@router.post("/topups")
def request_topup(body: TopupIn, background: BackgroundTasks, request: Request, user=Depends(require_user),
                  db: Database = Depends(get_db)):
    topup_id = topups.create(db, user["id"], body.amount, body.note)
    background.add_task(topup_telegram.notify_new, request.app, topup_id)  # to the owner's Telegram
    return {"item": topup_out(db.one("SELECT * FROM topup_requests WHERE id=?", (topup_id,)))}
