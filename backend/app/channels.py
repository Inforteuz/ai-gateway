"""Public channel status (owner's call 2026-11-29): one card per listed model, grouped by brand.

Each card shows whether the model answers, how fast, its uptime over 7/15/30 days and the
last HISTORY_POINTS hours as a strip of coloured marks.

Where the figures come from:
  * models served by the second source and the key pool (providers `omni`, `pool`): the
    hourly check in app/model_probe.py. A model's channels are its own row and the reserve
    rows its requests fall back to (`fallback_to`), as long as those are checked too. They are
    named by letter only ("A", "B"): which source stands behind a channel is never shown.
    An hour counts as answered when any check of a channel in it answered (two checks can
    share an hour when a round drifts), and as served when a client got an answer in it:
    the last-resort reserve is never checked on a schedule (limited credit), so a model that
    only answers through it shows as degraded, not down.
  * everything else (economy web-chat models, pictures, clips): real traffic — usage_logs
    and video_jobs — plus any one-off check in model_probes. Scheduled checks there would
    invite captchas or cost a real generation.

Only public model ids, display names and numbers leave this module.
"""
from __future__ import annotations

import time

from . import catalog, model_probe
from .db import Database

HOUR = 3600
HISTORY_POINTS = 45
PERIODS = (7, 15, 30)
FRESH_HOURS = 3              # a check older than this says nothing about "now"
TRAFFIC_FRESH_HOURS = 6      # traffic-based cards: no request for this long = no current state
LATENCY_SAMPLES = 24
PROBED = ("omni", "pool")
CACHE_TTL = 60.0
_cache: dict = {"at": 0.0, "data": None}


def _kind(r) -> str:
    up = r["upstream_name"]
    if up in catalog.VIDEO_UPSTREAMS or up in catalog.EXT_VIDEO_UPSTREAMS:
        return "video"
    if up == catalog.IMAGE_PRO_UPSTREAM or up in catalog.EXT_IMAGE_UPSTREAMS:
        return "image"
    return "chat"


def _median(xs: list[int]) -> int | None:
    if not xs:
        return None
    xs = sorted(xs)
    mid = len(xs) // 2
    return round(xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2)


def chain(rows: dict, model_id: str, limit: int = 4) -> list:
    """The model's own row, then the checked reserve rows its requests fall back to."""
    out, seen = [rows[model_id]], {model_id}
    nxt = rows[model_id]["fallback_to"]
    while nxt and nxt in rows and nxt not in seen and len(out) < limit:
        r = rows[nxt]
        if not r["enabled"] or r["provider"] not in PROBED:
            break
        out.append(r)
        seen.add(nxt)
        nxt = r["fallback_to"]
    return out


def probe_targets(db: Database) -> list[dict]:
    """Rows the hourly check covers: every listed omni/pool model and its checked reserves."""
    rows = {r["id"]: r for r in db.all("SELECT * FROM models")}
    out: dict[str, dict] = {}
    for r in rows.values():
        if not (r["enabled"] and r["listed"]) or r["provider"] not in PROBED or catalog.reserved_id(r["id"]):
            continue
        for c in chain(rows, r["id"]):
            out.setdefault(c["id"], {"id": c["id"], "upstream_name": c["upstream_name"], "provider": c["provider"]})
    return sorted(out.values(), key=lambda x: x["id"])


def _uptime(buckets: dict[int, str], now_h: int) -> dict:
    out = {}
    for days in PERIODS:
        since = now_h - days * 24
        vals = [s for h, s in buckets.items() if h > since]
        good = sum(1 for s in vals if s in ("ok", "warn"))
        bad = sum(1 for s in vals if s == "fail")
        out[str(days)] = round(100.0 * good / (good + bad), 2) if good + bad else None
    return out


def _probed_card(r, rows: dict, probes: dict, now_h: int, t: int, served: dict | None = None) -> dict:
    channels = chain(rows, r["id"])
    served = served or {}
    answered = {h for h, (ok, _bad) in served.get("hours", {}).items() if ok}
    per = []          # per channel: {hour: answered?}; one answer in the hour is enough
    for c in channels:
        hours: dict[int, bool] = {}
        for ts, ok, _ms in probes.get(c["id"], []):
            h = ts // HOUR
            hours[h] = hours.get(h, False) or bool(ok)
        per.append(hours)
    buckets: dict[int, str] = {}
    for h in set().union(*per):
        primary = per[0].get(h)
        if primary:
            buckets[h] = "ok"
        elif any(p.get(h) for p in per[1:]) or h in answered:
            buckets[h] = "warn"
        else:
            buckets[h] = "fail"

    def latest(cid):
        rs = probes.get(cid, [])
        return rs[-1] if rs and rs[-1][0] >= t - FRESH_HOURS * HOUR else None

    lasts = [latest(c["id"]) for c in channels]
    if lasts[0] and lasts[0][1]:
        state = "up"
    elif any(x and x[1] for x in lasts[1:]):
        state = "degraded"
    elif (served.get("last") or 0) >= max([t - FRESH_HOURS * HOUR] + [x[0] for x in lasts if x]):
        state = "degraded"      # the checks failed, yet clients got answers after them
    elif any(lasts):
        state = "down"
    else:
        state = "unknown"
    own = [ms for _ts, ok, ms in probes.get(r["id"], []) if ok and ms is not None][-LATENCY_SAMPLES:]
    checked = max((rs[-1][0] for c in channels if (rs := probes.get(c["id"]))), default=None)
    out_channels = []
    if len(channels) > 1:
        for i, (c, hours, last) in enumerate(zip(channels, per, lasts)):
            out_channels.append({
                "code": chr(ord("A") + i),
                "state": "unknown" if not last else ("up" if last[1] else "down"),
                "uptime": _uptime({h: "ok" if v else "fail" for h, v in hours.items()}, now_h)})
    return {"source": "check", "state": state, "latency_ms": _median(own), "checked_at": checked,
            "buckets": buckets, "uptime": _uptime(buckets, now_h), "channels": out_channels}


def _traffic_card(r, traffic: dict, probes: dict, latencies: dict, last_seen: dict, now_h: int) -> dict:
    counts: dict[int, list[int]] = {}       # hour -> [ok, bad]
    for h, ok, bad in traffic.get(r["id"], []):
        c = counts.setdefault(h, [0, 0])
        c[0] += ok
        c[1] += bad
    for ts, ok, _ms in probes.get(r["id"], []):
        c = counts.setdefault(ts // HOUR, [0, 0])
        c[0 if ok else 1] += 1
    buckets = {h: ("ok" if ok and not bad else "warn" if ok else "fail") for h, (ok, bad) in counts.items() if ok or bad}
    uptime = {}
    for days in PERIODS:
        since = now_h - days * 24
        ok = sum(v[0] for h, v in counts.items() if h > since)
        bad = sum(v[1] for h, v in counts.items() if h > since)
        uptime[str(days)] = round(100.0 * ok / (ok + bad), 2) if ok + bad else None
    recent = [h for h in buckets if h >= now_h - TRAFFIC_FRESH_HOURS]
    if not recent:
        state = "unknown"
    else:
        last = buckets[max(recent)]
        state = "up" if last == "ok" else "degraded" if last == "warn" else "down"
    lat = list(latencies.get(r["id"], [])) + [ms for _ts, ok, ms in probes.get(r["id"], []) if ok and ms is not None]
    probe_ts = [ts for ts, _ok, _ms in probes.get(r["id"], [])]
    checked = max([*probe_ts, *([last_seen[r["id"]]] if r["id"] in last_seen else [])], default=None)
    return {"source": "traffic", "state": state, "latency_ms": _median(lat[:LATENCY_SAMPLES]), "checked_at": checked,
            "buckets": buckets, "uptime": uptime, "channels": []}


def build(db: Database, t: int | None = None) -> dict:
    t = int(t or time.time())
    now_h = t // HOUR
    since = t - max(PERIODS) * 86400
    rows = {r["id"]: r for r in db.all("SELECT * FROM models")}
    visible = [r for r in rows.values()
               if r["enabled"] and r["listed"] and not catalog.internal_reserve(r)]
    probes: dict[str, list] = {}
    for p in db.all("SELECT model, ts, ok, latency_ms FROM model_probes WHERE ts >= ? AND COALESCE(error, '') <> ?"
                    " ORDER BY ts", (since, model_probe.LOCAL_OUTAGE)):
        probes.setdefault(p["model"], []).append((int(p["ts"]), bool(p["ok"]), p["latency_ms"]))
    traffic_ids = [r["id"] for r in visible if r["provider"] not in PROBED]
    traffic: dict[str, list] = {}
    latencies: dict[str, list[int]] = {}
    last_seen: dict[str, int] = {}
    # Checked models: answers clients got, whatever channel served them (see the module note).
    served: dict[str, dict] = {}
    checked_ids = [r["id"] for r in visible if r["provider"] in PROBED]
    if checked_ids:
        marks = ",".join("?" for _ in checked_ids)
        for x in db.all(
                f"SELECT model, created_at / {HOUR} AS h, COUNT(*) AS ok, MAX(created_at) AS last"
                f" FROM usage_logs WHERE model IN ({marks}) AND created_at >= ? AND status_code = 200"
                f" GROUP BY model, created_at / {HOUR}", (*checked_ids, since)):
            s = served.setdefault(x["model"], {"hours": {}, "last": 0})
            s["hours"][int(x["h"])] = (int(x["ok"]), 0)
            s["last"] = max(s["last"], int(x["last"]))
    if traffic_ids:
        marks = ",".join("?" for _ in traffic_ids)
        # Server-side failures only: a client's own 4xx says nothing about the model.
        for x in db.all(
                f"SELECT model, created_at / {HOUR} AS h,"
                f" SUM(CASE WHEN status_code = 200 THEN 1 ELSE 0 END) AS ok,"
                f" SUM(CASE WHEN status_code >= 500 OR status_code = 0 THEN 1 ELSE 0 END) AS bad,"
                f" MAX(CASE WHEN status_code = 200 OR status_code >= 500 OR status_code = 0 THEN created_at END) AS last"
                f" FROM usage_logs WHERE model IN ({marks}) AND created_at >= ? AND endpoint NOT LIKE 'videos%'"
                f" GROUP BY model, created_at / {HOUR}", (*traffic_ids, since)):
            traffic.setdefault(x["model"], []).append((int(x["h"]), int(x["ok"] or 0), int(x["bad"] or 0)))
            if x["last"] is not None:
                last_seen[x["model"]] = max(last_seen.get(x["model"], 0), int(x["last"]))
        for x in db.all(
                f"SELECT public_model AS model, created_at / {HOUR} AS h,"
                f" SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS ok,"
                f" SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS bad,"
                f" MAX(CASE WHEN status IN ('completed', 'failed') THEN created_at END) AS last"
                f" FROM video_jobs WHERE public_model IN ({marks}) AND created_at >= ?"
                f" GROUP BY public_model, created_at / {HOUR}", (*traffic_ids, since)):
            traffic.setdefault(x["model"], []).append((int(x["h"]), int(x["ok"] or 0), int(x["bad"] or 0)))
            if x["last"] is not None:
                last_seen[x["model"]] = max(last_seen.get(x["model"], 0), int(x["last"]))
        for mid in traffic_ids:
            lat = db.all("SELECT latency_ms, created_at FROM usage_logs WHERE model=? AND status_code=200"
                         " AND latency_ms IS NOT NULL AND endpoint NOT LIKE 'videos%' ORDER BY id DESC LIMIT ?",
                         (mid, LATENCY_SAMPLES))
            jobs = db.all("SELECT created_at, completed_at FROM video_jobs WHERE public_model=? AND status='completed'"
                          " AND completed_at IS NOT NULL ORDER BY seq DESC LIMIT ?", (mid, LATENCY_SAMPLES))
            latencies[mid] = [int(x["latency_ms"]) for x in lat] + \
                [int(j["completed_at"] - j["created_at"]) * 1000 for j in jobs]
            seen = [int(x["created_at"]) for x in lat[:1]] + [int(j["completed_at"]) for j in jobs[:1]]
            if seen:
                last_seen[mid] = max(seen + [last_seen.get(mid, 0)])

    groups: dict[str, list] = {}
    for r in sorted(visible, key=lambda r: catalog.display_order(r["id"])):
        card = (_probed_card(r, rows, probes, now_h, t, served.get(r["id"])) if r["provider"] in PROBED
                else _traffic_card(r, traffic, probes, latencies, last_seen, now_h))
        buckets = card.pop("buckets")
        card["history"] = [buckets.get(h, "none") for h in range(now_h - HISTORY_POINTS + 1, now_h + 1)]
        groups.setdefault(r["family"] or "", []).append(
            {"id": r["id"], "display_name": r["display_name"] or r["id"], "kind": _kind(r), **card})
    return {"updated_at": t, "interval": HOUR, "history_hours": HISTORY_POINTS, "periods": list(PERIODS),
            "groups": [{"family": f, "items": items} for f, items in groups.items()]}


def cached(db: Database) -> dict:
    data = _cache["data"]
    if data is None or time.monotonic() - _cache["at"] > CACHE_TTL:
        data = build(db)
        _cache.update(data=data, at=time.monotonic())
    return data
