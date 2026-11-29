"""Pelican monitor (owner's call 2026-11-30): the flagship models draw the same task every hour.

Every hour has one task (PROMPTS, ten of them in turn: a pelican on a bicycle, a tree that grows,
blossoms and bears fruit, and so on), the same for every model: an HTML page with an SVG
animation. The last KEEP pages of each model are kept and shown side by side on the status page
(a tab next to the channel status). A model that has quietly got worse, or been swapped for a
weaker one, shows it at a glance.

Which models: the flagships of each brand (DEFAULT_MODELS, or the comma list in the setting
`pelican_models`), only while they are enabled, listed and served by the hourly-checked sources
(app/channels.PROBED). Economy web-chat models never draw: scheduled traffic invites captchas.

Each model has a fixed slot in the hour (the hour shared out in list order), and the task is the
hour's, so within one hour all models answer the same task. One model at a time, so a round
never arrives as a burst. Nothing is billed: the request goes to the source directly, not through the gateway.

The pages are written by a model, so they are untrusted: the API serves each one with a CSP
sandbox (scripts run in an opaque origin, no network, no cookies), and the frontend frames it
with a sandboxed iframe on top of that. Framing is open (`frame-ancestors *`): under the CSP
sandbox the page's own origin is opaque, so 'self' (or X-Frame-Options) would never match our
status page. A drawing has nothing to click, so being framed elsewhere costs nothing.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

from fastapi.concurrency import run_in_threadpool

from . import catalog, channels, model_probe
from .db import Database

log = logging.getLogger("gateway.pelican")

# (key, short title shown on the page, what to animate). The key is stored with each drawing.
PROMPTS = (
    ("pelican", "Velosipeddagi pelikan", "a pelican riding a bicycle"),
    ("tree", "O'sayotgan daraxt", "a tree growing from a seed: the trunk rises, branches spread, leaves "
                                  "and blossoms open, then the fruit ripens"),
    ("lighthouse", "Tungi mayoq", "a lighthouse on a rocky shore at night, its beam sweeping over the waves "
                                  "under a starry sky"),
    ("balloon", "Havo shari", "a hot air balloon drifting over green hills while the day turns to sunset"),
    ("cat", "Kalava quvgan mushuk", "a cat chasing a rolling ball of yarn across a cosy room"),
    ("solar", "Quyosh tizimi", "the solar system: planets orbiting the sun at different speeds and the "
                               "moon circling the earth"),
    ("train", "Tog'dagi poyezd", "a steam train crossing a bridge between mountains, puffing smoke"),
    ("ocean", "Suv osti", "an underwater scene: fish swimming, seaweed swaying and bubbles rising"),
    ("city", "Kechga kirgan shahar", "a city skyline turning from day to night as the windows light up "
                                     "one by one"),
    ("butterfly", "Kapalak", "a butterfly coming out of its cocoon and flying between flowers"),
)


def prompt_text(subject: str) -> str:
    return f"Create an HTML page with an SVG animation of {subject} in 2D. No tests are needed."


def prompt_for(t: int) -> tuple:
    """The task of the hour that contains `t`."""
    return PROMPTS[(t // INTERVAL) % len(PROMPTS)]


PROMPT_BY_KEY = {k: (title, prompt_text(subject)) for k, title, subject in PROMPTS}
DEFAULT_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "gpt-6.2-astra", "gpt-6.2-sol",
                  "gemini-4-hydrogen", "gemini-3.8-flash", "deepseek-v4-pro", "deepseek-v4-flash", "grok-4.7")
INTERVAL = 3600          # each model draws once an hour, as the owner chose
TICK = 60                # how often the loop asks whether a drawing is due
FIRST_DELAY = 120        # after a restart, let the hourly check go first
KEEP = 10                # drawings kept per model
MAX_TOKENS = 16000
TIMEOUT = 420.0
STALE = int(TIMEOUT) + 120   # a drawing still "running" after this was cut off by a restart
MAX_HTML = 400_000
CACHE_TTL = 30.0
_cache: dict = {"at": 0.0, "data": None}

# Public error codes: what went wrong, never where.
ERRORS = ("timeout", "no_answer", "no_html", "interrupted", "http")

ART_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
        "font-src data:; media-src data: blob:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors *; sandbox allow-scripts"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "public, max-age=86400, immutable",
}


def configured(db: Database) -> list[str]:
    raw = (db.scalar("SELECT value FROM settings WHERE key='pelican_models'", default="") or "").strip()
    ids = [x.strip() for x in raw.split(",") if x.strip()] if raw else list(DEFAULT_MODELS)
    return list(dict.fromkeys(ids))


def models(db: Database, providers=channels.PROBED) -> list:
    """Model rows that draw, in the configured order."""
    rows = {r["id"]: r for r in db.all("SELECT * FROM models")}
    out = []
    for mid in configured(db):
        r = rows.get(mid)
        if (r and r["enabled"] and r["listed"] and r["provider"] in channels.PROBED
                and r["provider"] in providers and not catalog.internal_reserve(r)):
            out.append(r)
    return out


_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"```[ \t]*(?:html|htm|svg|xml)?[ \t]*\r?\n(.*?)```", re.S | re.I)
_START = re.compile(r"<!doctype\s+html|<html[\s>]|<svg[\s>]", re.I)


def extract(text: str | None) -> str | None:
    """The HTML page in a model's answer: a fenced block or the bare markup, else None."""
    if not text:
        return None
    text = _THINK.sub("", text)
    for chunk in [*_FENCE.findall(text), text]:
        m = _START.search(chunk)
        if not m:
            continue
        page = chunk[m.start():].strip()
        end = page.lower().rfind("</html>")
        if end != -1:
            page = page[:end + len("</html>")]
        elif page.lower().startswith("<svg"):
            end = page.lower().rfind("</svg>")
            page = page[:end + len("</svg>")] if end != -1 else page
        if len(page.encode()) <= MAX_HTML and "</svg>" in page.lower():
            return page
    return None


def _content(body: dict) -> str | None:
    msg = ((body.get("choices") or [{}])[0] or {}).get("message") or {}
    c = msg.get("content")
    if isinstance(c, list):
        c = "".join(p.get("text", "") for p in c if isinstance(p, dict))
    return c if isinstance(c, str) else None


def claim(db: Database, providers, t: int | None = None):
    """Pick the model whose drawing is due and mark it running; None when nothing is due.

    Only models whose source is configured (`providers`) take part. Runs inside the write
    lock, so two workers never pick the same drawing."""
    t = int(t or time.time())
    rows = models(db, providers)
    if not rows:
        return None
    with db.tx() as c:
        c.execute("UPDATE pelican_runs SET ok=0, error='interrupted' WHERE ok IS NULL AND ts < ?", (t - STALE,))
        last = {r["model"]: int(r["ts"]) for r in c.execute(
            "SELECT model, MAX(ts) AS ts FROM pelican_runs GROUP BY model").fetchall()}
        if c.execute("SELECT 1 FROM pelican_runs WHERE ok IS NULL LIMIT 1").fetchone():
            return None                       # one drawing at a time
        hour = t // INTERVAL * INTERVAL
        step = INTERVAL // len(rows)
        # A model is due once its slot in this hour has come and it has not drawn this hour yet.
        due = [r for i, r in enumerate(rows) if t >= hour + i * step and last.get(r["id"], 0) < hour]
        if not due:
            return None
        row = due[0]
        key = prompt_for(t)[0]
        run_id = c.execute("INSERT INTO pelican_runs(model, ts, prompt) VALUES (?, ?, ?) RETURNING id",
                           (row["id"], t, key)).fetchone()["id"]
    return run_id, row, key


def finish(db: Database, run_id: int, model_id: str, ok: bool, ms: int | None,
           page: str | None, error: str | None) -> None:
    with db.tx() as c:
        c.execute("UPDATE pelican_runs SET ok=?, duration_ms=?, html=?, error=? WHERE id=?",
                  (int(ok), ms, page if ok else None, None if ok else error, run_id))
        c.execute("""DELETE FROM pelican_runs WHERE model=? AND ok IS NOT NULL AND id NOT IN
                     (SELECT id FROM pelican_runs WHERE model=? ORDER BY ts DESC LIMIT ?)""",
                  (model_id, model_id, KEEP))
    _cache["data"] = None


async def draw_once(app) -> str | None:
    """Draw one due picture. Returns the model id, or None when nothing was due."""
    db = app.state.db
    settings = await run_in_threadpool(db.get_settings)
    sources = {p: s for p in channels.PROBED if (s := model_probe._source(settings, p))}
    picked = await run_in_threadpool(claim, db, set(sources)) if sources else None
    if not picked:
        return None
    run_id, row, key = picked
    base, headers = sources[row["provider"]]
    started = time.monotonic()
    ok, page, error = False, None, None
    try:
        r = await app.state.ext_http.post(
            base + "/chat/completions", headers=headers, timeout=TIMEOUT,
            json={"model": row["upstream_name"], "max_tokens": MAX_TOKENS, "stream": False,
                  "messages": [{"role": "user", "content": PROMPT_BY_KEY[key][1]}]})
        if r.status_code != 200:
            error = f"http_{r.status_code}"
        else:
            text = _content(r.json())
            page = extract(text)
            ok = page is not None
            error = None if ok else ("no_html" if text else "no_answer")
    except Exception as e:  # a drawing must never take the loop down
        error = "timeout" if "timeout" in type(e).__name__.lower() else "no_answer"
    ms = round((time.monotonic() - started) * 1000)
    await run_in_threadpool(finish, db, run_id, row["id"], ok, ms, page, error)
    return row["id"]


async def loop(app) -> None:
    await asyncio.sleep(FIRST_DELAY)
    while True:
        try:
            mid = await draw_once(app)
            if mid:
                log.info("pelican drawing: %s", mid)
        except Exception as e:
            log.warning("pelican drawing: %s", type(e).__name__)
        await asyncio.sleep(TICK)


def build(db: Database, t: int | None = None) -> dict:
    t = int(t or time.time())
    rows = models(db)
    ids = [r["id"] for r in rows]
    runs: dict[str, list] = {}
    if ids:
        marks = ",".join("?" for _ in ids)
        for x in db.all(f"SELECT id, model, ts, ok, duration_ms, error, prompt FROM pelican_runs"
                        f" WHERE model IN ({marks}) ORDER BY ts DESC, id DESC", tuple(ids)):
            lst = runs.setdefault(x["model"], [])
            if len(lst) >= KEEP + 1:          # the running one plus the kept ones
                continue
            ok = None if x["ok"] is None else bool(x["ok"])
            if ok is None and x["ts"] < t - STALE:
                ok = False
            err = x["error"] or ""
            lst.append({"id": int(x["id"]), "ts": int(x["ts"]), "ok": ok,
                        "prompt": x["prompt"] if x["prompt"] in PROMPT_BY_KEY else PROMPTS[0][0],
                        "duration_ms": x["duration_ms"],
                        "error": None if ok is not False else ("http" if err.startswith("http_") else
                                                                 err if err in ERRORS else "no_answer"),
                        "status": err[5:] if ok is False and err.startswith("http_") else None})
    groups: dict[str, dict] = {}
    hour, step = t // INTERVAL * INTERVAL, INTERVAL // max(1, len(rows))
    for i, r in enumerate(rows):
        mine = runs.get(r["id"], [])
        drawn = [x for x in mine if x["ok"] is not None]
        state = ("drawing" if mine and mine[0]["ok"] is None else
                 "none" if not drawn else "ok" if drawn[0]["ok"] else "fail")
        last = mine[0]["ts"] if mine else None
        g = groups.setdefault(r["family"] or "", {"family": r["family"] or "", "models": []})
        g["models"].append({"id": r["id"], "display_name": r["display_name"] or r["id"], "state": state,
                            "last_at": last,
                            "next_at": hour + i * step if (last or 0) < hour else hour + INTERVAL + i * step,
                            "runs": drawn[:KEEP]})
    return {"prompts": [{"key": k, "title": title, "text": prompt_text(subject)} for k, title, subject in PROMPTS],
            "current": prompt_for(t)[0], "next": prompt_for(hour + INTERVAL)[0], "next_at": hour + INTERVAL,
            "interval": INTERVAL, "keep": KEEP, "updated_at": t, "groups": list(groups.values())}


def cached(db: Database) -> dict:
    data = _cache["data"]
    if data is None or time.monotonic() - _cache["at"] > CACHE_TTL:
        data = build(db)
        _cache.update(data=data, at=time.monotonic())
    return data


def art(db: Database, run_id: int) -> str | None:
    return db.scalar("SELECT html FROM pelican_runs WHERE id=? AND ok=1", (run_id,), default=None)
