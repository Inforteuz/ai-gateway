"""Automatic, temporary switch-off of models that cannot answer right now.

A model whose latest real requests all failed on our side (5xx) is shown in the catalog as
"temporarily unavailable" and new requests to it are refused at once with
`model_temporarily_unavailable`, instead of waiting minutes for the same failure. Nothing is
generated to find this out: video and picture probes would cost credits, so the signal is the
outcome of requests that were made anyway (`usage_logs`, final outcome after the fallback chain).

The state is derived, never stored: every process computes it from the same rows.

  * switched off: the newest K counted outcomes are all failures (and, for chat models, they
    span at least MIN_SPAN seconds, so one burst of parallel failures does not do it);
  * back on, whichever comes first:
      - a success (the streak is broken),
      - a newer passing hourly probe (omni/pool rows, app/model_probe.py),
      - a browser account for its upstream became usable again (note_workers(), fed by
        app/cluster_watch.py: e.g. the owner signs a working account in),
      - the cooldown ran out: the next request is let through as a trial. The cooldown doubles
        with every failed trial, up to a cap, so a dead model is retried rarely. Failures that
        came before the switch-off took effect (a burst of retries) do not make it longer.

Manual settings win: `maintenance_models` is a separate flag this module never writes, and a
model listed in `auto_disable_exempt` (or `*` there for all) is never switched off.
"""
from __future__ import annotations

import json
import threading
import time

from . import catalog
from .db import Database

# kind -> (failures in a row, first cooldown s, longest cooldown s, min span of the streak s)
RULES = {
    # a clip takes minutes and has no fallback: two failures, then one trial per 6 h, 12 h, a day
    "video": (2, 6 * 3600, 24 * 3600, 0),
    # pictures are used more and one bad source image can fail a few edits in a row
    "image": (3, 30 * 60, 6 * 3600, 0),
    "chat": (5, 10 * 60, 3600, 60),
}
LOOKBACK = 14 * 86400            # older outcomes say nothing about now
MAX_ROWS = 12                    # enough for the longest streak the cooldown still grows on
CACHE_TTL = 20.0
# Outcomes that are not the model's fault: this module's own refusals, and video jobs cut by our
# own restart or a full queue (app/videos.py recover()). A used-up plan has its own switch
# (app/media_plan.py): the model must answer as soon as the plan is renewed, not hours later.
# An outage of our own internet connection (app/netcheck.py) says nothing about the model either.
IGNORED_ERRORS = ("external:plan_out", "network_down", "model_temporarily_unavailable", "video_interrupted", "queue_timeout")
# Rows that run on another upstream's browser tabs (cluster): `flow-pro` uses the Flow tabs,
# Image Pro draws on the Gemini tabs. DeepSeek channels all run on the "deepseek" tabs.
SHARED_TABS = {"flow-pro": "flow", "image-pro": "gemini"}
DEEPSEEK_CHANNELS = ("deepseek", "deepseek-chat", "deepseek-reasoner", "deepseek-v3", "deepseek-r1")
WORKERS_KEY = "model_gate_workers"
ABSENT_MIN = 30 * 60             # a tab must be gone this long before its return counts (note_workers)
STABLE_MIN = 15 * 60             # ... and then stay usable this long (longer than one session-watchdog cycle)
ERROR_CODE = "model_temporarily_unavailable"

_cache: dict[str, tuple[float, dict | None]] = {}
_lock = threading.Lock()


def kind(row) -> str:
    up, provider = row["upstream_name"], row["provider"]
    if (provider == "cluster" and up in catalog.VIDEO_UPSTREAMS) or (
            provider == "external" and up in catalog.EXT_VIDEO_UPSTREAMS):
        return "video"
    if (provider == "cluster" and up == catalog.IMAGE_PRO_UPSTREAM) or (
            provider == "external" and up in catalog.EXT_IMAGE_UPSTREAMS):
        return "image"
    return "chat"


def tabs_of(row) -> str | None:
    """The cluster worker model whose tabs serve this row (None: not a browser model)."""
    if row["provider"] != "cluster":
        return None
    up = row["upstream_name"]
    if up in DEEPSEEK_CHANNELS:
        return "deepseek"
    return SHARED_TABS.get(up, up)


def exempt(settings: dict, model_id: str) -> bool:
    names = {x.strip() for x in (settings.get("auto_disable_exempt") or "").split(",") if x.strip()}
    return "*" in names or model_id in names


def _group(db: Database, row) -> list[str]:
    """Rows that share the same tabs share their outcomes: both Flow models fail together."""
    if row["provider"] == "cluster" and row["upstream_name"] in catalog.VIDEO_UPSTREAMS:
        return [r["id"] for r in db.all(
            "SELECT id FROM models WHERE provider='cluster' AND upstream_name IN (?,?)", tuple(catalog.VIDEO_UPSTREAMS))]
    return [row["id"]]


def _workers_marks(settings: dict) -> dict:
    try:
        marks = json.loads(settings.get(WORKERS_KEY) or "{}")
    except ValueError:
        return {}
    return marks if isinstance(marks, dict) else {}


def compute(db: Database, row, settings: dict, t: int | None = None) -> dict | None:
    """None = available. Otherwise {"since", "until", "streak"} (until = when a trial is let through)."""
    if exempt(settings, row["id"]):
        return None
    t = int(time.time()) if t is None else t
    streak_len, first, cap, min_span = RULES[kind(row)]
    ids = _group(db, row)
    marks = ",".join("?" * len(ids))
    ignored = ",".join("?" * len(IGNORED_ERRORS))
    rows = db.all(
        f"SELECT status_code, created_at FROM usage_logs WHERE model IN ({marks}) AND created_at>=? "
        f"AND (status_code<400 OR status_code>=500) AND (error IS NULL OR error NOT IN ({ignored})) "
        "ORDER BY created_at DESC, id DESC LIMIT ?",
        (*ids, t - LOOKBACK, *IGNORED_ERRORS, MAX_ROWS))
    streak = []
    for r in rows:
        if int(r["status_code"] or 0) < 500:
            break
        streak.append(int(r["created_at"]))
    if len(streak) < streak_len:
        return None
    last, oldest = streak[0], streak[-1]
    if last - oldest < min_span:
        return None
    # Something said the model works again after its last failure
    if row["provider"] in ("omni", "pool"):
        probed = db.scalar(f"SELECT MAX(ts) FROM model_probes WHERE ok=1 AND model IN ({marks})", tuple(ids), 0)
        if int(probed or 0) > last:
            return None
    tabs = tabs_of(row)
    if tabs:
        gained = (_workers_marks(settings).get(tabs) or {}).get("gain") or 0
        if int(gained) > last:
            return None
    # Oldest first: the K-th failure switches it off; a failure after the pause ran out was a
    # trial and doubles the next pause; one inside the pause (in flight already) changes nothing.
    times = streak[::-1]
    level, until = 0, times[streak_len - 1] + first
    for f in times[streak_len:]:
        if f >= until:
            level += 1
            until = f + min(cap, first * 2 ** level)
    if t >= until:
        return None          # half-open: the next request is the trial
    return {"since": oldest, "until": until, "streak": len(streak)}


def state(db: Database, row, settings: dict | None = None) -> dict | None:
    """compute() behind a short per-process cache (the catalog asks for every model)."""
    now_m = time.monotonic()
    with _lock:
        hit = _cache.get(row["id"])
    if hit and hit[0] > now_m:
        return hit[1]
    result = compute(db, row, settings if settings is not None else db.get_settings())
    with _lock:
        _cache[row["id"]] = (now_m + CACHE_TTL, result)
    return result


def states(db: Database, rows, settings: dict) -> dict[str, dict]:
    """{model id: state} for the switched-off ones among `rows`."""
    out = {}
    for r in rows:
        s = state(db, r, settings)
        if s:
            out[r["id"]] = s
    return out


def forget() -> None:
    with _lock:
        _cache.clear()


def refusal(st: dict, t: int | None = None):
    from .common import ApiError
    t = int(time.time()) if t is None else t
    retry = max(60, int(st["until"]) - t)
    return ApiError(
        503, ERROR_CODE,
        "Bu model vaqtincha ishlamayapti: oxirgi so'rovlar yiqildi. Model qayta ishlaganda o'zi yonadi, "
        "hozircha boshqa modelni tanlang.",
        "server_error", headers={"Retry-After": str(retry)},
        en="This model is temporarily unavailable: its latest requests failed. It comes back on its own "
           "once it works again; choose another model for now.")


def note_workers(db: Database, ready: dict[str, set[int]], t: int | None = None) -> list[str]:
    """Remembers which browser tabs can serve each upstream; returns the upstreams that gained one.

    A tab that was not usable and now is (the owner signed an account in, an onboarding was
    finished) is the reason a switched-off model may work again, so its time is kept as "gain"
    and compute() lets requests through. Counted: a port never usable before, or one gone for at
    least ABSENT_MIN, once it has stayed usable for STABLE_MIN. Not counted:
      * a tab that drops out for one check and comes back (a session probe timing out under
        load): on 2026-12-02 such a blip switched the dead video models on within minutes;
      * tabs that look usable only because nobody checked them yet: right after the cluster
        program restarts, every tab is "usable" until the session watchdog (every 10 min)
        probes it. STABLE_MIN is longer than that cycle.
    The first sighting of an upstream is only a baseline. Written only when something changed.
    """
    t = int(time.time()) if t is None else t
    old = _workers_marks(db.get_settings())
    new, gained = {}, []
    for up in sorted(set(old) | set(ready)):
        now_ready = {int(p) for p in ready.get(up, set())}
        if up not in old:
            new[up] = {"ports": sorted(now_ready), "gain": 0, "gone": {}, "fresh": {}}
            continue
        prev = old[up]
        ports = {int(p) for p in prev.get("ports") or []}
        gone = {int(p): int(ts) for p, ts in (prev.get("gone") or {}).items()}
        fresh = {int(p): int(ts) for p, ts in (prev.get("fresh") or {}).items()}
        gain = int(prev.get("gain") or 0)
        for p in ports - now_ready:
            gone.setdefault(p, t)
        ports &= now_ready
        for p in set(fresh) - now_ready:
            del fresh[p]                     # not usable after all (e.g. the first probe failed)
        for p in now_ready - ports - set(fresh):
            since = gone.get(p)
            if since is not None and t - since < ABSENT_MIN:
                ports.add(p)                 # a blip: back without counting
                del gone[p]
            else:
                fresh[p] = t
        for p, since in list(fresh.items()):
            if t - since >= STABLE_MIN:
                ports.add(p)
                gone.pop(p, None)
                del fresh[p]
                if up not in gained:
                    gain = t
                    gained.append(up)
        new[up] = {"ports": sorted(ports), "gain": gain,
                   "gone": {str(p): ts for p, ts in sorted(gone.items()) if p not in ports},
                   "fresh": {str(p): ts for p, ts in sorted(fresh.items())}}
    if new != old:
        db.set_setting(WORKERS_KEY, json.dumps(new, sort_keys=True))
        if gained:
            forget()
    return gained


def ready_tabs(workers: list) -> dict[str, set[int]]:
    """From the cluster's worker list: tabs whose session is usable.

    Not counted: tabs waiting for the operator (`needs_attention`: login, quota) and tabs whose
    last session check failed (state COOLDOWN with no cooldown time left: wrong page, not
    onboarded, age-restricted). A tab resting after a request error still counts: it is the
    same account, and counting its return as a gain would switch a dead model on every 30 min.
    """
    out: dict[str, set[int]] = {}
    for w in workers or []:
        if not isinstance(w, dict) or not w.get("model"):
            continue
        out.setdefault(str(w["model"]), set())
        if w.get("needs_attention") or (w.get("state") == "COOLDOWN" and not w.get("cooldown_left")):
            continue
        out[str(w["model"])].add(int(w.get("browser_port") or 0))
    return out
