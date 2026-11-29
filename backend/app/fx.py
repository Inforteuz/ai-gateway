"""USD→UZS rate behind the catalog's reference prices.

Catalog rows carry a reference price in micro-USD (`models.ref_price_*_usd`); the
UZS columns billing actually charges are derived from them, the day's rate and
`price_ref_pct`. That keeps one number to edit per model instead of two, and a
rate move reprices the catalog without touching every row by hand.

A bad rate would mischarge every request, so a fetched value is only accepted
when it is inside SANE_MIN..SANE_MAX and within MAX_MOVE of the last good one.
Anything else keeps the stored rate: prices never move on a doubtful number.
"""
from __future__ import annotations

import asyncio
import logging

import httpx
from fastapi.concurrency import run_in_threadpool

log = logging.getLogger("fx")

MICRO = 1_000_000

# Central Bank of Uzbekistan, official daily rate. No key, no personal data sent.
RATE_URL = "https://cbu.uz/uz/arkhiv-kursov-valyut/json/USD/"
TIMEOUT = 10.0

# Guards on a fetched rate (micro-UZS per 1 USD).
SANE_MIN = 5_000 * MICRO
SANE_MAX = 50_000 * MICRO
MAX_MOVE = 0.10          # a single update may not move the rate by more than 10%

# Used only to seed an empty database; a real rate replaces it on the first fetch.
FALLBACK_RATE = 12_000 * MICRO


class RateRejected(Exception):
    """The fetched rate failed a sanity check and was not stored."""


def stored_rate(settings) -> int:
    """Last accepted rate in micro-UZS per USD."""
    try:
        value = int(settings.get("fx_usd_uzs") or 0)
    except (TypeError, ValueError):
        return FALLBACK_RATE
    return value if SANE_MIN <= value <= SANE_MAX else FALLBACK_RATE


def check(rate: int, previous: int | None) -> int:
    """Raises RateRejected unless `rate` is plausible on its own and next to `previous`."""
    if not SANE_MIN <= rate <= SANE_MAX:
        raise RateRejected(f"rate {rate / MICRO:.2f} outside "
                           f"{SANE_MIN / MICRO:.0f}..{SANE_MAX / MICRO:.0f}")
    if previous and abs(rate - previous) > previous * MAX_MOVE:
        raise RateRejected(f"rate {rate / MICRO:.2f} moves more than "
                           f"{MAX_MOVE:.0%} from {previous / MICRO:.2f}")
    return rate


def fetch(previous: int | None = None) -> tuple[int, str]:
    """(micro-UZS per USD, the rate's own date) straight from the bank.

    Synchronous: call it from async code via `run_in_threadpool`.
    """
    with httpx.Client(timeout=TIMEOUT) as client:
        payload = client.get(RATE_URL).raise_for_status().json()
    if not isinstance(payload, list) or not payload:
        raise RateRejected("unexpected payload shape")
    row = payload[0]
    rate = round(float(row["Rate"]) * MICRO)
    return check(rate, previous), str(row.get("Date") or "")


def _round_uzs(micro: int) -> int:
    """Catalog prices read better as round so'm than as an exact conversion."""
    step = 100 * MICRO if micro >= 1_000 * MICRO else 10 * MICRO
    return (micro + step // 2) // step * step


def price_micro_uzs(ref_micro_usd: int, rate: int, pct: int) -> int:
    """Charged price per 1M tokens, in micro-UZS."""
    if ref_micro_usd <= 0:
        return 0
    converted = ref_micro_usd * rate * pct // (100 * MICRO)
    return _round_uzs(converted) or converted


def ref_pct(settings) -> int:
    """Share of the reference price a client pays, as a percentage."""
    try:
        pct = int(settings.get("price_ref_pct") or 0)
    except (TypeError, ValueError):
        return 50
    return pct if 1 <= pct <= 1000 else 50


def reprice(db, rate: int | None = None, pct: int | None = None) -> int:
    """Rewrites the UZS price of every model that carries a reference price.

    Rows with no reference price (ref_price_*_usd = 0) keep the price an admin set
    by hand. Returns how many rows actually changed.
    """
    settings = db.get_settings()
    rate = rate if rate is not None else stored_rate(settings)
    pct = pct if pct is not None else ref_pct(settings)
    changed = 0
    with db.tx() as c:
        rows = c.execute("SELECT id, ref_price_in_usd, ref_price_out_usd, price_in_per_1m, price_out_per_1m "
                         "FROM models WHERE ref_price_in_usd > 0 OR ref_price_out_usd > 0").fetchall()
        for r in rows:
            want_in = (price_micro_uzs(r["ref_price_in_usd"], rate, pct)
                       if r["ref_price_in_usd"] else r["price_in_per_1m"])
            want_out = (price_micro_uzs(r["ref_price_out_usd"], rate, pct)
                        if r["ref_price_out_usd"] else r["price_out_per_1m"])
            if (want_in, want_out) == (r["price_in_per_1m"], r["price_out_per_1m"]):
                continue
            c.execute("UPDATE models SET price_in_per_1m=?, price_out_per_1m=? WHERE id=?",
                      (want_in, want_out, r["id"]))
            changed += 1
    return changed


def refresh(db) -> dict:
    """Fetches today's rate, stores it when it passes the checks, and reprices.

    Never raises: a refusal or a network error leaves prices exactly as they were.
    """
    previous = stored_rate(db.get_settings())
    try:
        rate, date = fetch(previous)
    except RateRejected as e:
        log.warning("USD rate not accepted, keeping %.2f: %s", previous / MICRO, e)
        return {"ok": False, "rate": previous, "reason": str(e)}
    except Exception as e:
        log.warning("USD rate fetch failed, keeping %.2f: %s", previous / MICRO, type(e).__name__)
        return {"ok": False, "rate": previous, "reason": type(e).__name__}
    db.set_setting("fx_usd_uzs", str(rate))
    db.set_setting("fx_usd_date", date)
    return {"ok": True, "rate": rate, "date": date, "repriced": reprice(db, rate)}


REFRESH_INTERVAL = 6 * 3600    # the bank publishes once a day; 6 h catches it without hammering


async def loop(app) -> None:
    """Keeps the catalog priced at the current rate."""
    while True:
        try:
            await run_in_threadpool(refresh, app.state.db)
        except Exception as e:
            log.warning("rate refresh loop: %s", type(e).__name__)
        await asyncio.sleep(REFRESH_INTERVAL)
