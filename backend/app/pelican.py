"""Pelican monitor (owner's call 2026-11-30): the flagship models draw the same tasks.

Since 2026-12-02 (owner's call, to cut the cost) each model draws each task once per CYCLE
(three days): a drawing that came out is kept and not asked again until the next cycle starts,
and a failed one is tried again when its task comes round (every ten hours). That is ten
drawings per model in three days instead of one an hour.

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

Getting a drawing out of every model (2026-11-30, many cards stayed empty; 2026-12-03, owner's
call: "there must always be a result there"):
  * the answer is streamed: a page takes minutes, and a source that waits for the whole answer
    before sending a byte is cut off by its own idle timeout;
  * an answer without a page (one model only announced its plan) is asked once more with a
    stricter prompt (STRICT); a quick error (a refusal, a dropped connection) is asked once more
    as it was;
  * a channel that cannot draw, or runs out of time (TIMEOUT per try, BUDGET for the whole
    drawing: on 2-dek one drawing waited 15 minutes), passes the task to the next channel on the
    model's chain (app/channels.chain): the same `*-zaxira` and other reserves a user's request
    falls back to. The drawing is shown under the model's name; which channel drew it is kept
    in `via` and the log for the admin, never on the public page. The unchecked last-resort
    reserve never draws (its credit is for users);
  * a drawing cut off by a restart is drawn again in the same hour.

Paying users come first: a channel whose hourly check failed, or that answered less than
MIN_UPTIME of its checks over the last HEALTH_HOURS, gets no drawing. With no healthy channel
the model skips the hour ("paused").

The card of a task that did not come out is never empty: it shows the model's last good drawing
(the page names that drawing's own task and date). A drawing is never made up: every page shown
came from the model's chain.

Web-chat accounts never draw (owner's call 2026-11-30): on 30-noy at 00:40 UTC a drawing went
to the DeepSeek web chat, its stream died after ~40 s, the source retried on every account and
all three were locked ("invalid token"). A channel whose own upstream is a web-chat account
(deepseek-web/..., any `-web` source, or a row in the `pelican_webchat` setting) is never asked;
the model's other channels draw for it. A model with no other channel keeps its saved drawing.

The pages are written by a model, so they are untrusted: the API serves each one with a CSP
sandbox (scripts run in an opaque origin, no network, no cookies), and the frontend frames it
with a sandboxed iframe on top of that. Framing is open (`frame-ancestors *`): under the CSP
sandbox the page's own origin is opaque, so 'self' (or X-Frame-Options) would never match our
status page. A drawing has nothing to click, so being framed elsewhere costs nothing.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

import httpx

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


# Added on the second try, after an answer that carried no page.
STRICT = ("\n\nReply with the finished page only: one ```html code block holding a single self-contained "
          "HTML file with the SVG, CSS and JavaScript inline. Write the whole file in this reply. "
          "No plan, no explanation, no tools, no files.")


def cycle_start(t: int) -> int:
    return t // CYCLE * CYCLE


def drawn_this_cycle(db_or_cursor, t: int) -> dict[str, set]:
    """model -> the task keys it has a good drawing of in the cycle that contains `t`."""
    sql, args = "SELECT DISTINCT model, prompt FROM pelican_runs WHERE ok=1 AND ts >= ?", (cycle_start(t),)
    rows = (db_or_cursor.all(sql, args) if isinstance(db_or_cursor, Database)
            else db_or_cursor.execute(sql, args).fetchall())
    out: dict[str, set] = {}
    for r in rows:
        out.setdefault(r["model"], set()).add(r["prompt"])
    return out


def prompt_for(t: int) -> tuple:
    """The task of the hour that contains `t`."""
    return PROMPTS[(t // INTERVAL) % len(PROMPTS)]


PROMPT_BY_KEY = {k: (title, prompt_text(subject)) for k, title, subject in PROMPTS}
DEFAULT_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "gpt-6.2-astra", "gpt-6.2-sol",
                  "gemini-4-hydrogen", "gemini-3.8-flash", "deepseek-v4-pro", "deepseek-v4-flash", "grok-4.7")
INTERVAL = 3600          # the tasks take turns hour by hour
CYCLE = 3 * 86400        # each task is drawn once per model per cycle, then kept (module note)
TICK = 60                # how often the loop asks whether a drawing is due
FIRST_DELAY = 120        # after a restart, let the hourly check go first
KEEP = 10                # drawings kept per model
MAX_TOKENS = 16000
# Measured on prod (2026-12-02): a good drawing takes 15-160 s, the slowest model ~4 min.
TIMEOUT = 240.0          # one try
READ_GAP = 90.0          # the longest silence inside a streamed answer
BUDGET = 600.0           # every try of one drawing together, on every channel
MIN_TRY = 45.0           # less time than this left: no new try
QUICK = 60.0             # an error sooner than this is asked once more on the same channel
RETRY_PAUSE = 5.0
STALE = int(BUDGET) + 120    # a drawing still "running" after this was cut off by a restart
HEALTH_HOURS = 24
MIN_UPTIME = 0.75
# An upstream on a web-chat account: scheduled traffic there locks the account (module note).
WEB_CHAT = re.compile(r"(?:^|/)web(?:[-_]?chat)?(?:/|$)|(?:^|/)[a-z0-9.-]*[-_/]web(?:/|$)", re.I)
# Rows whose bare id the source resolves to a web chat. The router sends `deepseek-v4-pro` and
# `deepseek-v4-flash` to the DeepSeek web chat, so their own upstream column shows no `-web`;
# the same is true of the Gemini web chat. A setting, so a changed route needs no deploy.
WEB_CHAT_MODELS = ("deepseek-v4-pro", "deepseek-v4-flash", "gemini-4-hydrogen")
MAX_HTML = 400_000
CACHE_TTL = 30.0
_cache: dict = {"at": 0.0, "data": None}

# Public error codes: what went wrong, never where.
ERRORS = ("timeout", "no_answer", "no_html", "interrupted", "http", "paused")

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


def web_chat_models(db: Database) -> set:
    raw = db.scalar("SELECT value FROM settings WHERE key='pelican_webchat'", default=None)
    if raw is None:                       # no setting yet: the known web-chat rows
        return set(WEB_CHAT_MODELS)
    return {x.strip() for x in raw.split(",") if x.strip()}


def web_chat(row, ids=frozenset()) -> bool:
    """Whether the row is served by a web-chat account (see the module note)."""
    return row["id"] in ids or bool(WEB_CHAT.search(row["upstream_name"] or ""))


def drawable(db_or_rows, row, chat_ids) -> bool:
    """Whether any channel on the row's chain may draw at all (not a web chat)."""
    rows = db_or_rows if isinstance(db_or_rows, dict) else {r["id"]: r for r in db_or_rows.all("SELECT * FROM models")}
    if row["id"] not in rows:
        return False
    return any(not web_chat(c, chat_ids) for c in channels.chain(rows, row["id"]))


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


def usable_channels(db: Database, row, providers, t: int) -> list[tuple[int, dict]]:
    """(index on the chain, row) of the channels that may draw now; see the module note."""
    rows = {r["id"]: r for r in db.all("SELECT * FROM models")}
    if row["id"] not in rows:
        return []
    chain = channels.chain(rows, row["id"])
    ids = [c["id"] for c in chain]
    marks = ",".join("?" for _ in ids)
    checks: dict[str, list] = {}
    for p in db.all(f"SELECT model, ts, ok FROM model_probes WHERE model IN ({marks}) AND ts >= ?"
                    " AND COALESCE(error, '') <> ? ORDER BY ts", (*ids, t - HEALTH_HOURS * 3600, model_probe.LOCAL_OUTAGE)):
        checks.setdefault(p["model"], []).append((int(p["ts"]), bool(p["ok"])))
    out = []
    for i, c in enumerate(chain):
        mine = checks.get(c["id"], [])
        fresh = mine and mine[-1][0] >= t - channels.FRESH_HOURS * 3600 and mine[-1][1]
        if c["provider"] in providers and fresh and sum(ok for _ts, ok in mine) >= MIN_UPTIME * len(mine):
            out.append((i, c))
    return out


def _prune(c, model_id: str) -> None:
    """Keep the last KEEP results, the last good drawing of each task whatever its age (the page
    shows one card per task), and the last skip."""
    c.execute("""DELETE FROM pelican_runs WHERE model=? AND ok IS NOT NULL
                 AND id NOT IN (SELECT id FROM pelican_runs WHERE model=? AND COALESCE(error, '') <> 'paused'
                                ORDER BY ts DESC, id DESC LIMIT ?)
                 AND id NOT IN (SELECT MAX(id) FROM pelican_runs WHERE model=? AND ok=1 GROUP BY prompt)
                 AND id NOT IN (SELECT id FROM pelican_runs WHERE model=? AND error='paused'
                                ORDER BY ts DESC, id DESC LIMIT 1)""",
              (model_id, model_id, KEEP, model_id, model_id))


def claim(db: Database, providers, t: int | None = None):
    """Pick the model whose drawing is due and mark it running; None when nothing is due.

    Returns (run_id, row, key, channels). A due model with no healthy channel is marked as
    skipped for the hour instead, and None is returned. Only models whose source is configured
    (`providers`) take part. Runs inside the write lock, so two workers never pick the same drawing."""
    t = int(t or time.time())
    rows = models(db, providers)
    if not rows:
        return None
    with db.tx() as c:
        c.execute("UPDATE pelican_runs SET ok=0, error='interrupted' WHERE ok IS NULL AND ts < ?", (t - STALE,))
        # A drawing cut off by a restart does not count: the model draws again this hour.
        last = {r["model"]: int(r["ts"]) for r in c.execute(
            "SELECT model, MAX(ts) AS ts FROM pelican_runs WHERE COALESCE(error, '') <> 'interrupted'"
            " GROUP BY model").fetchall()}
        if c.execute("SELECT 1 FROM pelican_runs WHERE ok IS NULL LIMIT 1").fetchone():
            return None                       # one drawing at a time
        hour = t // INTERVAL * INTERVAL
        step = INTERVAL // len(rows)
        key = prompt_for(t)[0]
        done = drawn_this_cycle(c, t)
        # A model is due once its slot in this hour has come, it has not drawn this hour yet, and
        # it has no good drawing of the hour's task in this cycle (module note).
        due = [r for i, r in enumerate(rows) if t >= hour + i * step and last.get(r["id"], 0) < hour
               and key not in done.get(r["id"], set())]
        if not due:
            return None
        chat_ids = web_chat_models(db)
        for row in due:
            if not drawable(db, row, chat_ids):
                continue                      # web chat only: it keeps its saved drawing (module note)
            usable = usable_channels(db, row, providers, t)
            usable = [u for u in usable if u[1]["provider"] in providers and not web_chat(u[1], chat_ids)]
            if not usable:
                # No healthy channel: skip the hour and let the next model due have it.
                c.execute("INSERT INTO pelican_runs(model, ts, prompt, ok, duration_ms, error)"
                          " VALUES (?, ?, ?, 0, 0, 'paused')", (row["id"], t, key))
                _prune(c, row["id"])
                continue
            run_id = c.execute("INSERT INTO pelican_runs(model, ts, prompt) VALUES (?, ?, ?) RETURNING id",
                               (row["id"], t, key)).fetchone()["id"]
            _cache["data"] = None
            return run_id, row, key, usable
    _cache["data"] = None
    return None


def finish(db: Database, run_id: int, model_id: str, ok: bool, ms: int | None,
           page: str | None, error: str | None, via: int = 0) -> None:
    with db.tx() as c:
        c.execute("UPDATE pelican_runs SET ok=?, duration_ms=?, html=?, error=?, via=? WHERE id=?",
                  (int(ok), ms, page if ok else None, None if ok else error, via, run_id))
        _prune(c, model_id)
    _cache["data"] = None


async def _read_stream(r) -> str:
    parts = []
    async for line in r.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        for ch in chunk.get("choices") or []:
            delta = (ch or {}).get("delta") or {}
            if isinstance(delta.get("content"), str):
                parts.append(delta["content"])
    return "".join(parts)


async def _ask(app, base: str, headers: dict, upstream: str, prompt: str, timeout: float) -> tuple[str | None, str | None]:
    """One request. Returns (answer text, None) or (None, error code)."""
    body = {"model": upstream, "max_tokens": MAX_TOKENS, "stream": True,
            "messages": [{"role": "user", "content": prompt}]}

    async def go():
        async with app.state.ext_http.stream(
                "POST", base + "/chat/completions", headers=headers, json=body,
                timeout=httpx.Timeout(timeout, read=min(READ_GAP, timeout))) as r:
            if r.status_code != 200:
                return None, f"http_{r.status_code}"
            if "event-stream" in r.headers.get("content-type", ""):
                return await _read_stream(r), None
            return _content(json.loads(await r.aread())), None     # a source that does not stream

    try:
        return await asyncio.wait_for(go(), timeout)
    except Exception as e:  # a drawing must never take the loop down
        name = type(e).__name__.lower()
        return None, "timeout" if "timeout" in name else "no_answer"


async def _channel(app, source: tuple, ch, prompt: str, started: float) -> tuple[str | None, str]:
    """Up to two tries on one channel (module note). Returns (page, None) or (None, error code)."""
    base, headers = source
    ask, error = prompt, "no_answer"
    for _ in range(2):
        left = BUDGET - (time.monotonic() - started)
        if left < MIN_TRY:
            return None, error if error != "no_answer" else "timeout"
        t0 = time.monotonic()
        text, err = await _ask(app, base, headers, ch["upstream_name"], ask, min(TIMEOUT, left))
        page = extract(text)
        if page is not None:
            return page, None
        error = err or ("no_html" if text else "no_answer")
        if error == "no_html":
            ask = prompt + STRICT             # it announced its plan only: once more, stricter
        elif error == "timeout" or time.monotonic() - t0 > QUICK:
            break                             # a slow failure: the next channel gets the task
        else:
            await asyncio.sleep(RETRY_PAUSE)  # a quick refusal or a dropped connection: once more
    return None, error


async def draw_once(app) -> str | None:
    """Draw one due picture. Returns the model id, or None when nothing was drawn."""
    db = app.state.db
    settings = await run_in_threadpool(db.get_settings)
    sources = {p: s for p in channels.PROBED if (s := model_probe._source(settings, p))}
    picked = await run_in_threadpool(claim, db, set(sources)) if sources else None
    if not picked:
        return None
    run_id, row, key, usable = picked
    started = time.monotonic()
    ok, page, error, via, tried = False, None, "no_answer", 0, []
    for i, ch in usable:
        if BUDGET - (time.monotonic() - started) < MIN_TRY:
            break
        page, err = await _channel(app, sources[ch["provider"]], ch, PROMPT_BY_KEY[key][1], started)
        tried.append(f"{ch['id']}:{err or 'ok'}")
        if page is not None:
            ok, error, via = True, None, i
            break
        error = err
    ms = round((time.monotonic() - started) * 1000)
    await run_in_threadpool(finish, db, run_id, row["id"], ok, ms, page, error, via)
    # Which channel drew it is for the admin only (the log and `via`), never the public page.
    log.info("pelican %s %s: %s (%.0f s)", row["id"], key, " -> ".join(tried) or "no channel", ms / 1000)
    return row["id"]


async def loop(app) -> None:
    await asyncio.sleep(FIRST_DELAY)
    while True:
        try:
            await draw_once(app)              # logs what it drew
        except Exception as e:
            log.warning("pelican drawing: %s", type(e).__name__)
        await asyncio.sleep(TICK)


def build(db: Database, t: int | None = None) -> dict:
    t = int(t or time.time())
    rows = models(db)
    all_rows = {r["id"]: r for r in db.all("SELECT * FROM models")}
    chat_ids = web_chat_models(db)
    ids = [r["id"] for r in rows]
    runs: dict[str, list] = {}
    if ids:
        marks = ",".join("?" for _ in ids)
        for x in db.all(f"SELECT id, model, ts, ok, duration_ms, error, prompt, via FROM pelican_runs"
                        f" WHERE model IN ({marks}) ORDER BY ts DESC, id DESC", tuple(ids)):
            lst = runs.setdefault(x["model"], [])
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
    start = cycle_start(t)
    done = drawn_this_cycle(db, t)

    def next_slot(model_id: str, i: int, last: int | None) -> int:
        """The next hour whose task this model still lacks in this cycle, else the next cycle."""
        mine_done = done.get(model_id, set())
        for k in range(len(PROMPTS) + 1):
            h = hour + k * INTERVAL
            if h >= start + CYCLE:
                break
            if prompt_for(h)[0] not in mine_done and (k > 0 or (last or 0) < hour):
                return h + i * step
        return start + CYCLE + i * step

    for i, r in enumerate(rows):
        mine = runs.get(r["id"], [])
        attempts = [x for x in mine if x["ok"] is not None and x["error"] != "paused"]
        # One card per task: its latest good drawing, or its latest try when none came out.
        best: dict[str, dict] = {}
        for x in attempts:
            cur = best.get(x["prompt"])
            if cur is None or (x["ok"] and not cur["ok"]):
                best[x["prompt"]] = x
        drawn = sorted(best.values(), key=lambda x: (x["ts"], x["id"]), reverse=True)
        paused = next((x for x in mine if x["error"] == "paused"), None)
        saved = next((x for x in drawn if x["ok"]), None)
        # A task that did not come out shows the model's last good drawing (module note).
        drawn = [x if x["ok"] or not saved else
                 {**x, "shown": {k: saved[k] for k in ("id", "ts", "prompt", "duration_ms")}} for x in drawn]
        state = ("webchat" if not drawable(all_rows, r, chat_ids) else
                 "drawing" if mine and mine[0]["ok"] is None else
                 "paused" if mine and mine[0] is paused else
                 "none" if not attempts else "ok" if attempts[0]["ok"] else "fail")
        last = mine[0]["ts"] if mine else None          # a skipped hour counts for the next slot
        g = groups.setdefault(r["family"] or "", {"family": r["family"] or "", "models": []})
        g["models"].append({"id": r["id"], "display_name": r["display_name"] or r["id"], "state": state,
                            "last_at": next((x["ts"] for x in mine if x["error"] != "paused"), None),
                            "next_at": None if state == "webchat" else next_slot(r["id"], i, last),
                            "done": len(done.get(r["id"], set())),
                            "paused_at": paused["ts"] if state == "paused" else None,
                            # Its own row never draws, so it always shows the saved drawing.
                            "saved": saved if saved and (state == "webchat" or saved not in drawn[:KEEP]) else None,
                            "runs": drawn[:KEEP]})
    return {"prompts": [{"key": k, "title": title, "text": prompt_text(subject)} for k, title, subject in PROMPTS],
            "current": prompt_for(t)[0], "next": prompt_for(hour + INTERVAL)[0], "next_at": hour + INTERVAL,
            "interval": INTERVAL, "keep": KEEP, "cycle": CYCLE, "cycle_ends": start + CYCLE,
            "updated_at": t, "groups": list(groups.values())}


def cached(db: Database) -> dict:
    data = _cache["data"]
    if data is None or time.monotonic() - _cache["at"] > CACHE_TTL:
        data = build(db)
        _cache.update(data=data, at=time.monotonic())
    return data


def art(db: Database, run_id: int) -> str | None:
    return db.scalar("SELECT html FROM pelican_runs WHERE id=? AND ok=1", (run_id,), default=None)
