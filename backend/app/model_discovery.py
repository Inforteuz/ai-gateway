"""New Claude, GPT and Gemini models join the catalog by themselves (owner's call 2026-12-20).

Every CHECK_EVERY seconds the sources are asked which models they serve now:
  * the background router (OR): `claude/` (the Claude subscription) and `chatgpt/` (ChatGPT);
  * the Gemini key pool: its own model list.
Effort variants (`-low`, `-high`, ...) are folded into their base model. A base model that no
catalog row serves and that was not seen before is new. The first round only records what is
there (a baseline), so turning this on does not flood the catalog with everything the sources
list today; only models that appear after that are taken in.

A new model then goes through, in order, and stops at the first failure:
  1. one real request (it must answer);
  2. a speed check: a streamed answer, time to the first word and words per second;
  3. the site's benchmark (app/benchmark.py, the same 30 tasks the other models took), sent to
     the source directly so nothing is billed and no key is needed;
  4. a catalog row copied from the newest listed model of the same family and tier (opus,
     sonnet, haiku, fable; astra, sol, terra, luna...; flash, flash-lite, pro...), so price,
     limits and its backup chain come from a known sibling;
  5. a site notification to everyone ("new_model", three languages) and a Telegram note to the
     owner.
A model with no sibling to take a price from, or that fails a step, is not added; the owner
gets a Telegram note and it is tried again after RETRY_AFTER, at most MAX_TRIES times.

The state lives in setting `model_discovery_seen` ({base id: {status, at, tries}}). Setting
`model_discovery_enabled` = "0" switches it off.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from fastapi.concurrency import run_in_threadpool

from . import capacity, monitor, refine
from .benchmark import TASKS
from .db import Database

log = logging.getLogger("gateway.model_discovery")

CHECK_EVERY = 6 * 3600
FIRST_DELAY = 300
RETRY_AFTER = 24 * 3600
MAX_TRIES = 3
STATE_KEY = "model_discovery_seen"
LOCK_KEY = "last_model_discovery_at"
REQUEST_TIMEOUT = 120.0
BENCH_PAUSE = 2.5
SPEED_PROMPT = "Explain in about 120 words why the sky is blue."

# Where each family's models are listed: (provider of the catalog row, upstream prefix).
SOURCES = {
    "claude": ("omni", "claude/"),
    "gpt": ("omni", "chatgpt/"),
    "gemini": ("pool", ""),
}
# A base model of each family; anything else the source lists (images, speech, embeddings,
# "-thinking" twins) is not a chat model for the catalog.
PATTERNS = {
    "claude": re.compile(r"^claude-(opus|sonnet|haiku|fable)-\d+(?:-\d+)?$"),
    "gpt": re.compile(r"^gpt-\d+(?:\.\d+)?-(astra|sol|terra|luna|mini|nano)(?:-ultra)?$"),
    "gemini": re.compile(r"^gemini-\d+(?:\.\d+)?-(flash-lite|flash|pro|[a-z]+)$"),
}
EFFORT_SUFFIX = re.compile(r"-(minimal|none|low|medium|high|xhigh|max)$")
DATE_SUFFIX = re.compile(r"-\d{8}$")
SKIP_WORDS = ("image", "tts", "audio", "embed", "realtime", "banana", "thinking", "tiered", "sonar", "search")


def base_id(raw: str, prefix: str) -> str:
    """`chatgpt/gpt-6.4-sol-high` -> `gpt-6.4-sol`; `claude/claude-opus-6-20270101` -> `claude-opus-6`."""
    name = raw[len(prefix):] if prefix and raw.startswith(prefix) else raw
    return DATE_SUFFIX.sub("", EFFORT_SUFFIX.sub("", name))


def tier(family: str, model_id: str) -> str | None:
    """The part of the name that says which line of the family it is: opus, sol-ultra, flash-lite..."""
    if family == "claude":
        m = re.match(r"^claude-([a-z]+)-", model_id)
    elif family == "gpt":
        m = re.match(r"^gpt-[\d.]+-([a-z]+(?:-ultra)?)$", model_id)
    else:
        m = re.match(r"^gemini-[\d.]+-([a-z-]+)$", model_id)
    return m.group(1) if m else None


def _version(model_id: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", model_id))


def display_name(family: str, model_id: str) -> str:
    """claude-opus-6-1 -> Claude Opus 6.1; gpt-6.4-astra-ultra -> GPT-6.4 Astra Ultra; gemini-4-flash-lite -> Gemini 4 Flash Lite."""
    if family == "claude":
        _, line, *nums = model_id.split("-")
        return f"Claude {line.title()} {'.'.join(nums)}"
    if family == "gpt":
        m = re.match(r"^gpt-([\d.]+)-(.+)$", model_id)
        return f"GPT-{m.group(1)} " + " ".join(w.title() for w in m.group(2).split("-")) if m else model_id
    m = re.match(r"^gemini-([\d.]+)-(.+)$", model_id)
    return f"Gemini {m.group(1)} " + " ".join(w.title() for w in m.group(2).split("-")) if m else model_id


def candidates(family: str, listed_ids: list[str]) -> set[str]:
    """Base chat models of `family` among the ids a source lists."""
    _, prefix = SOURCES[family]
    out = set()
    for raw in listed_ids:
        if prefix and not raw.startswith(prefix):
            continue
        b = base_id(raw, prefix)
        if any(w in b for w in SKIP_WORDS) or not PATTERNS[family].match(b):
            continue
        out.add(b)
    return out


def known_ids(db: Database) -> set[str]:
    """Every model the catalog already serves, by its id and by its upstream name (with and without prefix)."""
    out = set()
    for r in db.all("SELECT id, upstream_name FROM models"):
        out.add(r["id"])
        up = str(r["upstream_name"] or "")
        out.add(up)
        out.add(DATE_SUFFIX.sub("", up.split("/", 1)[-1]))
    return out


def sibling(db: Database, family: str, model_id: str) -> dict | None:
    """The newest listed model of the same family and tier, to copy price and settings from."""
    want = tier(family, model_id)
    if not want:
        return None
    rows = [dict(r) for r in db.all("SELECT * FROM models WHERE family=? AND listed=1 AND enabled=1", (family,))]
    same = [r for r in rows if tier(family, r["id"]) == want]
    return max(same, key=lambda r: _version(r["id"])) if same else None


def _source(settings: dict, provider: str) -> tuple[str, dict] | None:
    if provider == "omni":
        if not capacity.omni_ready(settings):
            return None
        base, key = settings["omni_base_url"], settings["omni_api_key"]
    else:
        base, key = (settings.get("pool_base_url") or "").strip(), (settings.get("pool_api_key") or "").strip()
        if not base or not key:
            return None
    return base.rstrip("/"), {"Authorization": f"Bearer {key}", "User-Agent": refine.USER_AGENT}


# --- the checks ----------------------------------------------------------------------------------------------------
async def _chat(client, base: str, headers: dict, model: str, prompt: str, max_tokens: int = 700) -> tuple[str, float, str | None]:
    started = time.monotonic()
    try:
        r = await client.post(base + "/chat/completions", headers=headers, timeout=REQUEST_TIMEOUT,
                              json={"model": model, "max_tokens": max_tokens, "stream": False,
                                    "messages": [{"role": "user", "content": prompt}]})
        ms = (time.monotonic() - started) * 1000
        if r.status_code != 200:
            return "", ms, f"HTTP {r.status_code}"
        msg = (r.json().get("choices") or [{}])[0].get("message") or {}
        return str(msg.get("content") or ""), ms, None
    except Exception as e:
        return "", (time.monotonic() - started) * 1000, type(e).__name__


async def speed_check(client, base: str, headers: dict, model: str) -> dict | None:
    """Time to the first word (s) and words per second of one streamed answer, or None."""
    started = time.monotonic()
    first, text, usage = None, "", None
    try:
        async with client.stream("POST", base + "/chat/completions", headers=headers, timeout=REQUEST_TIMEOUT,
                                 json={"model": model, "max_tokens": 400, "stream": True,
                                       "stream_options": {"include_usage": True},
                                       "messages": [{"role": "user", "content": SPEED_PROMPT}]}) as r:
            if r.status_code != 200:
                return None
            async for line in r.aiter_lines():
                if not line.startswith("data:") or line[5:].strip() in ("", "[DONE]"):
                    continue
                try:
                    obj = json.loads(line[5:])
                except ValueError:
                    continue
                usage = obj.get("usage") or usage
                for ch in obj.get("choices") or []:
                    piece = (ch.get("delta") or {}).get("content") or ""
                    if piece and first is None:
                        first = time.monotonic()
                    text += piece
    except Exception:
        return None
    if first is None or not text.strip():
        return None
    end = time.monotonic()
    tokens = int((usage or {}).get("completion_tokens") or 0) or max(1, len(text) // 4)
    gen = max(0.05, end - first)
    return {"ttft_s": round(first - started, 2), "tokens_per_s": round(tokens / gen, 1), "total_ms": round((end - started) * 1000)}


async def benchmark(client, base: str, headers: dict, model: str, tasks=None, pause: float | None = None) -> dict | None:
    """{category: (correct, total, avg_ms)}; None when over 30% of the requests failed for technical reasons."""
    by_cat: dict[str, list] = {}
    pause = BENCH_PAUSE if pause is None else pause
    for i, t in enumerate(tasks or TASKS):
        if i and pause:
            await asyncio.sleep(pause)
        answer, ms, error = await _chat(client, base, headers, model, t.prompt)
        try:
            ok = bool(answer) and bool(t.check(answer))
        except Exception:
            ok = False
        by_cat.setdefault(t.category, []).append((ok, ms, error))
    results = [x for v in by_cat.values() for x in v]
    if sum(1 for x in results if x[2]) > len(results) * 0.3:
        return None
    return {k: (sum(1 for x in v if x[0]), len(v), int(sum(x[1] for x in v) / len(v))) for k, v in by_cat.items()}


# --- writing it down -----------------------------------------------------------------------------------------------
def add_model(db: Database, family: str, model_id: str, provider_prefix: str, src: dict) -> dict:
    """A listed catalog row for the new model, copied from its sibling `src`."""
    name, src_name = display_name(family, model_id), src.get("display_name") or src["id"]
    row = dict(src)
    row.update(id=model_id, upstream_name=f"{provider_prefix}{model_id}", display_name=name, listed=1, enabled=1,
               created_at=int(time.time()))
    for k in ("description", "description_ru", "description_en"):
        if row.get(k):
            row[k] = str(row[k]).replace(src_name, name)
    cols = list(row)
    with db.tx() as c:
        c.execute(f"INSERT INTO models({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
                  " ON CONFLICT (id) DO NOTHING", tuple(row[k] for k in cols))
    return row


def save_benchmark(db: Database, model_id: str, result: dict) -> None:
    ts = int(time.time())
    with db.tx() as c:
        for cat, (ok, total, avg_ms) in result.items():
            c.execute("INSERT INTO benchmark_results(model, kategoriya, jami, togri, o_rtacha_ms, yangilandi)"
                      " VALUES (?,?,?,?,?,?) ON CONFLICT(model, kategoriya) DO UPDATE SET jami=excluded.jami,"
                      " togri=excluded.togri, o_rtacha_ms=excluded.o_rtacha_ms, yangilandi=excluded.yangilandi",
                      (model_id, cat, total, ok, avg_ms, ts))


def notify_all(db: Database, name: str, score: str, speed: dict, sibling_name: str) -> int:
    ttft, tps = speed["ttft_s"], speed["tokens_per_s"]
    title = {"uz": f"Yangi model: {name}", "ru": f"Новая модель: {name}", "en": f"New model: {name}"}
    body = {
        "uz": f"{name} katalogga qo‘shildi. Benchmark: {score}. Birinchi javob ~{ttft} s, ~{tps} token/s. "
              f"Narxi {sibling_name} bilan bir xil.",
        "ru": f"{name} добавлена в каталог. Бенчмарк: {score}. Первый ответ ~{ttft} с, ~{tps} токенов/с. "
              f"Цена как у {sibling_name}.",
        "en": f"{name} was added to the catalog. Benchmark: {score}. First word in ~{ttft} s, ~{tps} tokens/s. "
              f"Priced like {sibling_name}.",
    }
    with db.tx() as c:
        return int(c.execute(
            "INSERT INTO notifications(kind, audience, title_ru, title_uz, title_en, body_ru, body_uz, body_en,"
            " created_by, created_at) VALUES ('new_model','all',?,?,?,?,?,?,NULL,?)",
            (title["ru"], title["uz"], title["en"], body["ru"], body["uz"], body["en"], int(time.time()))).lastrowid or 0)


def _load_state(settings: dict) -> dict | None:
    raw = settings.get(STATE_KEY)
    if raw is None:
        return None
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _start_round(db: Database) -> bool:
    with db.tx() as c:
        now = int(time.time())
        last = db.scalar("SELECT value FROM settings WHERE key=?", (LOCK_KEY,), default="0")
        if last.isdecimal() and now - int(last) < CHECK_EVERY:
            return False
        c.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                  (LOCK_KEY, str(now)))
        return True


async def _listed(client, base: str, headers: dict) -> list[str]:
    r = await client.get(base + "/models", headers=headers, timeout=30.0)
    if r.status_code != 200:
        return []
    return [str(m.get("id") or "") for m in (r.json().get("data") or []) if isinstance(m, dict)]


async def onboard(app, family: str, model_id: str, base: str, headers: dict, prefix: str) -> tuple[str, str]:
    """(status, line for the owner). Status: added, failed or no_sibling."""
    db: Database = app.state.db
    client = app.state.ext_http
    upstream = f"{prefix}{model_id}"
    src = await run_in_threadpool(sibling, db, family, model_id)
    if not src:
        return "no_sibling", f"{model_id}: oilada bir xil turdagi model yo‘q, narxni belgilab bo‘lmadi — qo‘shilmadi."
    answer, _, error = await _chat(client, base, headers, upstream, "Reply with exactly one word: ok", max_tokens=16)
    if error or not answer.strip():
        return "failed", f"{model_id}: so‘rovga javob bermadi ({error or 'bo‘sh javob'})."
    speed = await speed_check(client, base, headers, upstream)
    if not speed:
        return "failed", f"{model_id}: tezlik o‘lchovi o‘tmadi (stream javob bermadi)."
    result = await benchmark(client, base, headers, upstream)
    if result is None:
        return "failed", f"{model_id}: benchmark paytida texnik xatolar ko‘p — natija ishonchsiz."
    ok = sum(v[0] for v in result.values())
    total = sum(v[1] for v in result.values())
    score = f"{ok}/{total} ({round(100 * ok / total)}%)"
    row = await run_in_threadpool(add_model, db, family, model_id, prefix, src)
    await run_in_threadpool(save_benchmark, db, model_id, result)
    from . import model_probe
    await run_in_threadpool(model_probe.record, db, model_id, True, speed["total_ms"], None)
    sib = src.get("display_name") or src["id"]
    await run_in_threadpool(notify_all, db, row["display_name"], score, speed, sib)
    return "added", (f"{row['display_name']} ({model_id}) katalogga qo‘shildi: benchmark {score}, "
                     f"birinchi javob {speed['ttft_s']} s, {speed['tokens_per_s']} token/s, narxi {sib} dan.")


async def check_once(app, *, force: bool = False) -> list[str]:
    """One round. Returns the lines sent to the owner."""
    db: Database = app.state.db
    settings = await run_in_threadpool(db.get_settings)
    if str(settings.get("model_discovery_enabled", "1")).strip() != "1":
        return []
    if not force and not await run_in_threadpool(_start_round, db):
        return []
    state = _load_state(settings)
    baseline = state is None
    state = state or {}
    known = await run_in_threadpool(known_ids, db)
    now = int(time.time())
    found: list[tuple[str, str, str, dict, str]] = []
    for family, (provider, prefix) in SOURCES.items():
        src = _source(settings, provider)
        if not src:
            continue
        base, headers = src
        try:
            listed = await _listed(app.state.ext_http, base, headers)
        except Exception as e:
            log.warning("model list of %s: %s", family, type(e).__name__)
            continue
        for mid in sorted(candidates(family, listed)):
            if mid in known or f"{prefix}{mid}" in known:
                continue
            seen = state.get(mid)
            if baseline:
                state[mid] = {"status": "baseline", "at": now}
                continue
            if seen and (seen.get("status") in ("baseline", "added")
                         or seen.get("tries", 0) >= MAX_TRIES or now - int(seen.get("at", 0)) < RETRY_AFTER):
                continue
            found.append((family, mid, base, headers, prefix))
    lines = []
    for family, mid, base, headers, prefix in found:
        try:
            status, line = await onboard(app, family, mid, base, headers, prefix)
        except Exception as e:
            log.exception("onboarding %s failed", mid)
            status, line = "failed", f"{mid}: ichki xato ({type(e).__name__})."
        prev = state.get(mid) or {}
        state[mid] = {"status": status, "at": int(time.time()), "tries": int(prev.get("tries", 0)) + (status != "added")}
        lines.append(("Yangi model qo‘shildi: " if status == "added" else "Yangi model topildi, lekin: ") + line)
    await run_in_threadpool(db.set_setting, STATE_KEY, json.dumps(state, sort_keys=True))
    if baseline:
        log.info("model discovery: baseline of %d models the catalog does not list", len(state))
    for line in lines:
        ok, detail = await monitor.send_telegram(app, line)
        if not ok and detail != "Telegram sozlanmagan":
            log.warning("discovery note not sent: %s", detail)
        log.info("model discovery: %s", line)
    return lines


async def loop(app) -> None:
    await asyncio.sleep(FIRST_DELAY)
    while True:
        try:
            await check_once(app)
        except Exception:
            log.exception("error in the model discovery loop")
        await asyncio.sleep(600)
