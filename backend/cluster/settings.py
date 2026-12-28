"""Cluster settings. All values come from SF_CLUSTER_* environment variables.

When integrated with the gateway backend, the connection is configured through the
`cluster_base_url` and `cluster_api_key` keys of the backend's `settings` table.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
# Proxy list file. The code directory is read-only (the service runs as a
# different user), so it lives in the writable state directory; otherwise the
# list would not persist and would be re-downloaded on every restart.
PROXIES_FILE = Path(os.getenv("SF_CLUSTER_PROXIES_FILE",
                              "/var/lib/ai-gateway/cluster/proxies.txt"))
PROFILES_DIR = BASE_DIR.parent / "data" / "browser_profiles"

# HTTP gateway
HOST = os.getenv("SF_CLUSTER_HOST", "127.0.0.1")
PORT = int(os.getenv("SF_CLUSTER_PORT", "8800"))

# Bearer token (empty disables auth; local dev only)
API_KEY = os.getenv("SF_CLUSTER_API_KEY", "")
SEARCH_URL = os.getenv("SF_CLUSTER_SEARCH_URL", "").strip()
SEARCH_TIMEOUT = float(os.getenv("SF_CLUSTER_SEARCH_TIMEOUT", "10"))
# Keyless public search API that tops up the results when SearXNG gives too few usable links
# (its engines get blocked or return redirect links). Only the query is sent. "" turns it off.
SEARCH_FALLBACK_URL = os.getenv("SF_CLUSTER_SEARCH_FALLBACK_URL", "https://api.keenable.ai/v1/search/public").strip()
SEARCH_FALLBACK_TITLE = os.getenv("SF_CLUSTER_SEARCH_FALLBACK_TITLE", "ai-gateway").strip()

# CDP ports (running Chromium instances)
CDP_PORTS = [int(p) for p in os.getenv("SF_CLUSTER_CDP_PORTS", "9222,9223,9224,9225").split(",") if p.strip()]

# Logging
LOG_LEVEL = os.getenv("SF_CLUSTER_LOG_LEVEL", "INFO").upper()
LOG_JSON = os.getenv("SF_CLUSTER_LOG_JSON", "0").strip().lower() in {"1", "true", "yes"}

# Per-request timeout (seconds)
REQUEST_TIMEOUT = int(os.getenv("SF_CLUSTER_REQUEST_TIMEOUT", "60"))

# A tab that shows neither answer text nor its stop button this long after the
# prompt went out has not started, and will not: the message was not accepted, a
# dialog is in the way, the page hung. Measured 2026-10-25: such tabs held a request
# for the full REQUEST_TIMEOUT (one Gemini tab 65 s, two Qwen tabs 60 s each)
# while another tab of the same model answered in 7 s. Past this point the
# balancer moves on to the next tab. A model that is thinking shows its stop
# button, so long reasoning is not cut. 0 disables the check.
ANSWER_START_TIMEOUT = float(os.getenv("SF_CLUSTER_ANSWER_START_TIMEOUT", "30"))

# Pause videos on idle tabs every this many seconds (0 disables). Chrome has no GPU
# here, so a page video is decoded and composited on the CPU at 60 fps. Measured
# 2026-11-11: Venice's full-screen background video kept one core at ~98% around
# the clock on an otherwise idle server (package 82 C); paused, 1.6% and the
# renderer went from 20% to 2%. A launch flag does not help: --autoplay-policy
# still lets MUTED videos autoplay, and background videos are muted.
VIDEO_QUIET_INTERVAL = int(os.getenv("SF_CLUSTER_VIDEO_QUIET_INTERVAL", "120"))
# A stale stop button is not useful progress. Only explicit fast-effort
# requests get this first-text budget; high/default effort keeps its budget.
ANSWER_FIRST_TEXT_TIMEOUT = float(os.getenv("SF_CLUSTER_FIRST_TEXT_TIMEOUT", "30"))
# With an already configured stand-in, do not try every account of a stalled
# provider first. 0 disables early spill on failure (busy spill is unchanged).
SPILL_AFTER_FAILURES = int(os.getenv("SF_CLUSTER_SPILL_AFTER_FAILURES", "2"))

# An answer that is still GROWING is not cut at REQUEST_TIMEOUT: each new piece of
# text moves the tab's deadline ANSWER_GROWTH_GRACE seconds on, up to
# ANSWER_MAX_SECONDS in all. Measured 2026-10-25: qwen writing a whole HTML file
# for a coding agent needed over 60 s; the tab was killed mid-answer, the second
# tab started from zero and was killed too, and the request failed after 126 s
# with the model working the whole time. A tab that shows nothing is still given
# up early (ANSWER_START_TIMEOUT); one whose text stops changing, at the old limit.
ANSWER_GROWTH_GRACE = float(os.getenv("SF_CLUSTER_ANSWER_GROWTH_GRACE", "30"))
ANSWER_MAX_SECONDS = float(os.getenv("SF_CLUSTER_ANSWER_MAX_SECONDS", "170"))

# Context and history
# Context window. Web-chat providers accept long text, but the whole
# conversation goes into ONE text field, so the limit is set on our side. It
# must be generous: coding agents carry several files and tool results in the
# context.
MAX_HISTORY_TURNS = int(os.getenv("SF_CLUSTER_MAX_HISTORY", "24"))
MAX_TURN_CHARS = int(os.getenv("SF_CLUSTER_MAX_TURN_CHARS", "12000"))
# Agent clients resend their tool history on every turn. Keeping every old
# exchange makes browser-backed providers spend time uploading and reading
# context that is no longer needed. The current task and latest tool result
# are handled separately by compose.py; this cap only trims older history.
AGENT_MAX_HISTORY_TURNS = int(os.getenv("SF_CLUSTER_AGENT_MAX_HISTORY", "16"))

# Upper limit for the whole prompt (characters). Beyond it the OLDEST turns are
# dropped; the last question and recent context are always kept.
# 320,000 characters ~ 128,000 tokens.
MAX_PROMPT_CHARS = int(os.getenv("SF_CLUSTER_MAX_PROMPT_CHARS", "320000"))

# Minimum size of the current question (last message) that is never truncated,
# so the user's actual request stays intact even when the context is full.
MIN_CURRENT_CHARS = int(os.getenv("SF_CLUSTER_MIN_CURRENT_CHARS", "48000"))

# Queue: when the only instance is busy, a request waits this many seconds.
# If more than the limit are already waiting, a new one gets 503 queue_full at once.
QUEUE_WAIT_SECONDS = int(os.getenv("SF_CLUSTER_QUEUE_WAIT", "45"))
QUEUE_MAX_WAITING = int(os.getenv("SF_CLUSTER_QUEUE_MAX", "4"))

# Overall deadline of one request (queue + recovery + retries).
# MUST be lower than the gateway's non-streaming wait limit (SF_UPSTREAM_TIMEOUT,
# 300s); otherwise the gateway cuts first and the client gets a generic 504
# instead of the actual reason.
REQUEST_DEADLINE = int(os.getenv("SF_CLUSTER_REQUEST_DEADLINE", "200"))

# For streaming requests, wait this long before sending HTTP headers.
# Errors detected within this window (queue full, unsupported, no model) return
# the proper HTTP status; later ones become an SSE `error` event.
STREAM_PREFLIGHT_SECONDS = float(os.getenv("SF_CLUSTER_STREAM_PREFLIGHT", "12"))
TOOL_PREFLIGHT_SECONDS = max(0.0, float(os.getenv("SF_CLUSTER_TOOL_PREFLIGHT", "1")))

# How long to hold a request while an instance is recovering (seconds).
# If it recovers in time the request is resent, otherwise it fails.
HEAL_WAIT_SECONDS = int(os.getenv("SF_CLUSTER_HEAL_WAIT_SECONDS", "150"))

# Interval for auto-recovering a frozen Chrome instance (seconds).
# 0 = disabled. Frequent checks are cheap: a single HTTP request.
SELF_HEAL_INTERVAL = int(os.getenv("SF_CLUSTER_SELF_HEAL_INTERVAL", "45"))

# Proxy health check interval (seconds). 0 = disabled.
# When a proxy plan expires, proxies stop working all at once; the watchdog
# swaps them for working ones from the list without stopping Chrome.
PROXY_HEALTH_INTERVAL = int(os.getenv("SF_CLUSTER_PROXY_HEALTH_INTERVAL", "300"))

# Rescan when the last scan is older than this
SCAN_REFRESH_INTERVAL = int(os.getenv("SF_CLUSTER_SCAN_INTERVAL", "30"))

# DeepSeek direct browserless API token (.env: DEEPSEEK_USER_TOKEN)
DEEPSEEK_USER_TOKEN = os.getenv("DEEPSEEK_USER_TOKEN", "").strip()
# Automatically clean up temporary chat sessions after request
DEEPSEEK_AUTO_CLEANUP = os.getenv("SF_DEEPSEEK_AUTO_CLEANUP", "1").strip().lower() in ("1", "true", "yes")

# DeepSeek model aliases
DEEPSEEK_MODEL_ALIASES = {
    "deepseek",
    "deepseek-chat",
    "deepseek-v3",
    "deepseek-reasoner",
    "deepseek-r1",
}

# Per-model cooldown times (seconds)
MODEL_COOLDOWNS = {
    "deepseek": 30,
    "qwen": 30,
    "chatgpt": 45,
    "genspark": 30,
    "deepai": 15,
    "zai": 45,
    "grok": 60,
    "chatbotapp": 30,
    "chatbotchatapp": 15,
}

# Name the model introduces itself with (.env: SF_ASSISTANT_NAME or SF_BRAND_NAME)
ASSISTANT_NAME = (os.getenv("SF_ASSISTANT_NAME", "").strip()
                  or os.getenv("SF_BRAND_NAME", "").strip() or "AI Gateway")

# Priority order for `auto` requests
DEFAULT_PRIORITY_ORDER = [
    "deepseek", "chatgpt", "qwen",
    # Free, login-less providers: tried last for `auto`
    "deepai", "venice", "chatbotchatapp", "chatbotapp",
    "genspark", "zai", "grok",
    # Gemini: still being evaluated, hidden in the catalog
    "gemini",
]

# Image generation/editing has a different measured speed profile from text:
# Gemini is usually fastest, followed by ChatGPT and Qwen. Keep this separate
# from the text order so an automatic image request does not wait behind a
# slower or text-first provider. Explicit model requests still honour the
# requested provider.
IMAGE_PRIORITY_ORDER = ["gemini", "chatgpt", "qwen"]

# --- Keywords that classify a response as "not a real answer" -----------------
# Three categories, each with a different cooldown length.

# 1) Temporary rate limit / anti-bot wall: short cooldown (default x2)
RATE_LIMIT_KEYWORDS = [
    "высокая нагрузка", "сильно загружен",
    "too many requests", "rate limit", "rate-limit",
    "please wait", "try again later", "slow down",
    "connect im", "drag the slider",
    "security verification", "puzzle", "captcha",
    "unusual activity", "verify you are human",
]

# 2) Daily/monthly quota exhausted: LONG cooldown (QUOTA_COOLDOWN).
# IMPORTANT: such text is NEVER returned as an answer; otherwise an error
# message would be sold as an "answer" and billed.
QUOTA_KEYWORDS = [
    "used all your free",
    "free chats for today",
    "daily limit", "daily quota",
    "upgrade to a paid plan", "upgrade your plan",
    "you've reached your limit", "you have reached your limit",
    "limit reached", "quota exceeded", "out of credits",
    "no credits remaining", "insufficient credits",
    "достигнут лимит", "лимит исчерпан",
    # Qwen: the limit notice is not a chat reply, it appears separately on the page
    "reached today's chat limit", "today's chat limit", "upgrade your membership",
]

# Quota phrases searched in the PAGE text after an empty answer: only exact provider
# banners (the page also contains the user's question, so generic words are excluded).
QUOTA_PAGE_KEYWORDS = [
    "reached today's chat limit", "today's chat limit", "upgrade your membership",
    "used all your free", "free chats for today",
    "you've reached your limit", "you have reached your limit",
    # Gemini's composer banner when an account's limit is used up (2026-12-03):
    # "Достигнут лимит · Сбросится 08:40" / "Limit reached · Resets 08:40"
    "достигнут лимит", "limit reached · resets",
]

# 2b) Transient provider-side failure (server error, disconnect).
# Not a block: it usually clears up within seconds, so it gets the shortest
# cooldown and the worker returns to service quickly.
PROVIDER_ERROR_KEYWORDS = [
    "there was an issue connecting",
    # Grok answers like this on a free account under load
    "under heavy usage", "high demand",
    "something went wrong",
    "an error occurred while processing",
    "network error", "service unavailable",
    "internal server error", "please try again",
    "произошла ошибка", "сервис недоступен",
]

# 3) Session expired / login required: operator intervention needed
LOGIN_KEYWORDS = [
    "sign in to continue", "please sign in", "please log in",
    "log in to continue", "session expired", "you are logged out",
    "create an account to", "sign up to continue",
    "войдите в аккаунт", "сессия истекла",
]

# Worker cooldown after quota exhaustion (default 1 hour).
QUOTA_COOLDOWN = int(os.getenv("SF_CLUSTER_QUOTA_COOLDOWN", "3600"))
# The provider answered "too many requests" / rate limited: this worker rests for this long
# (other healthy workers take the traffic meanwhile). Keeps the load on the provider low.
RATE_LIMIT_COOLDOWN = int(os.getenv("SF_CLUSTER_RATE_LIMIT_COOLDOWN", "900"))

# When login is required (operator must sign in manually): default 10 minutes
LOGIN_COOLDOWN = int(os.getenv("SF_CLUSTER_LOGIN_COOLDOWN", "600"))

# Short cooldown on a transient provider failure: default 20 seconds
PROVIDER_ERROR_COOLDOWN = int(os.getenv("SF_CLUSTER_PROVIDER_ERROR_COOLDOWN", "20"))

# Lost connection to the browser (tab reloaded/crashed): not the provider's
# fault but an infrastructure failure. Very short cooldown, then retry at once.
TRANSPORT_ERROR_COOLDOWN = int(os.getenv("SF_CLUSTER_TRANSPORT_ERROR_COOLDOWN", "5"))

# When all matching workers are cooling down, the balancer waits up to this
# many seconds (instead of returning 503). Default 25 seconds.
MAX_COOLDOWN_WAIT = float(os.getenv("SF_CLUSTER_MAX_COOLDOWN_WAIT", "25"))

# How often the session probe (watchdog) runs (seconds)
SESSION_PROBE_INTERVAL = int(os.getenv("SF_CLUSTER_SESSION_PROBE", "600"))
# If a lightweight provider/session probe times out, retry just that unhealthy
# tab soon; a 10-minute normal watchdog interval otherwise strands recovered
# tabs for most of the hour's useful traffic window.
SESSION_PROBE_RETRY_INTERVAL = int(os.getenv("SF_CLUSTER_SESSION_PROBE_RETRY", "30"))
# Upper bound for one tab's probe, the wait for its lock included. Without it one
# hung CDP call (or a long request holding the lock) stopped the watchdog: on
# 2026-11-30 no tab was probed for 20 h and broken Flow tabs were never noticed.
# A recovering probe may reload the home page (15 s) and check again.
# --- Page repair after a failed request (pool.WorkerTab.heal_soon) ---
HEAL_GAP = int(os.getenv("SF_CLUSTER_HEAL_GAP", "300"))          # one repair per tab and reason in this time
HEAL_TIMEOUT = float(os.getenv("SF_CLUSTER_HEAL_TIMEOUT", "90"))
HEALED_REST = 60                                                  # a repaired Flow tab waits this long, not 30 min
# A send that failed faster than this met a page that was not ready yet: worth a second try there
SEND_RETRY_WITHIN = float(os.getenv("SF_CLUSTER_SEND_RETRY_WITHIN", "8"))
SESSION_PROBE_TIMEOUT = float(os.getenv("SF_CLUSTER_SESSION_PROBE_TIMEOUT", "60"))

# Approximate tokenization (not real, but matches the backend's CHARS_PER_TOKEN_EST=2.5)
CHARS_PER_TOKEN = 2.5

# --- proxy pool ---------------------------------------------------------------
# Download the proxy list from a URL (e.g. a webshare.io direct download link)
PROXY_LIST_URL = os.getenv("SF_CLUSTER_PROXY_URL", "")

# Periodic refresh (seconds); 0 = off
PROXY_REFRESH_INTERVAL = int(os.getenv("SF_CLUSTER_PROXY_REFRESH", "3600"))

# How many Chromium instances run without a proxy (with the host's own IP).
# The remaining instances use the proxy list.
PROXY_DIRECT_SLOTS = int(os.getenv("SF_CLUSTER_PROXY_DIRECT_SLOTS", "1"))

# --- Attachments (image / file upload) ----------------------------------------

# Temporary file directory. Empty means the system /tmp.
# IMPORTANT: Chrome must be able to see this directory (same host).
ATTACHMENT_DIR = os.getenv("SF_CLUSTER_ATTACHMENT_DIR", "") or None

# Maximum size of a single file (default 12 MB)
MAX_ATTACHMENT_BYTES = int(os.getenv("SF_CLUSTER_MAX_ATTACHMENT_BYTES", str(12 * 1024 * 1024)))

# Total limit for all files in one request (default 30 MB)
MAX_ATTACHMENTS_TOTAL_BYTES = int(
    os.getenv("SF_CLUSTER_MAX_ATTACHMENTS_TOTAL", str(30 * 1024 * 1024)))

# Maximum number of files per request
MAX_ATTACHMENTS = int(os.getenv("SF_CLUSTER_MAX_ATTACHMENTS", "6"))

# A request longer than the provider's input field: send instructions + history as an
# attached context.txt instead of cutting them (providers that accept files). "0" = always cut.
OVERFLOW_TO_FILE = os.getenv("SF_CLUSTER_OVERFLOW_FILE", "1") not in ("0", "false", "no")

# Timeout for downloading a file from an external URL
ATTACHMENT_FETCH_TIMEOUT = float(os.getenv("SF_CLUSTER_ATTACHMENT_TIMEOUT", "20"))

# Allowed MIME types. An empty set allows every type (not recommended).
ALLOWED_ATTACHMENT_MIMES = {
    m.strip().lower()
    for m in os.getenv(
        "SF_CLUSTER_ALLOWED_MIMES",
        "image/png,image/jpeg,image/jpg,image/webp,image/gif,image/bmp,"
        "application/pdf,text/plain,text/csv,text/markdown,application/json,"
        "application/msword,"
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document,"
        "application/vnd.ms-excel,"
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    ).split(",")
    if m.strip()
}

# Requests with attachments wait longer for the answer, since the model has to
# read the file (added on top of REQUEST_TIMEOUT).
ATTACHMENT_EXTRA_TIMEOUT = int(os.getenv("SF_CLUSTER_ATTACHMENT_EXTRA_TIMEOUT", "40"))

# --- Chat history cleanup -----------------------------------------------------

# Whether chats are deleted automatically. If the provider keeps chats, the
# list grows without bound and stored conversations feed the provider's
# "memory", which raises the risk of mixing users' contexts.
CHAT_CLEANUP_ENABLED = os.getenv("SF_CLUSTER_CHAT_CLEANUP", "1") not in ("0", "false", "no")

# How often cleanup runs (seconds). Default 30 minutes.
CHAT_CLEANUP_INTERVAL = int(os.getenv("SF_CLUSTER_CHAT_CLEANUP_INTERVAL", "1800"))

# At most this many chats are deleted per cleanup run, to avoid straining the
# site's UI and raising anti-bot suspicion.
CHAT_CLEANUP_BATCH = int(os.getenv("SF_CLUSTER_CHAT_CLEANUP_BATCH", "10"))

# Number of newest chats kept in the sidebar (0 deletes all).
CHAT_CLEANUP_KEEP = int(os.getenv("SF_CLUSTER_CHAT_CLEANUP_KEEP", "3"))

# --- Renderer memory guard (see memory_guard.py) ------------------------------

# Background check interval (seconds); 0 disables auto-recovery (the manual button still works).
MEM_GUARD_INTERVAL = int(os.getenv("SF_CLUSTER_MEM_GUARD_INTERVAL", "120"))

# RSS+swap limit for a site's renderer (MB). When the ChatGPT renderer grew past
# ~1 GB, swap filled up and ~44% of requests timed out.
MEM_GUARD_THRESHOLD_MB = int(os.getenv("SF_CLUSTER_MEM_GUARD_MB", "900"))

# Minimum time between auto-recoveries of one instance (seconds) and the daily cap.
MEM_GUARD_MIN_GAP = int(os.getenv("SF_CLUSTER_MEM_GUARD_MIN_GAP", "1800"))
MEM_GUARD_MAX_PER_DAY = int(os.getenv("SF_CLUSTER_MEM_GUARD_MAX_PER_DAY", "6"))

# How long to wait for the old renderer process to exit after the site tab closes (seconds).
MEM_GUARD_PID_WAIT = float(os.getenv("SF_CLUSTER_MEM_GUARD_PID_WAIT", "20"))

# Instances whose recovery restarts the Chrome unit (comma-separated). Only applies when the
# instance hosts a provider from `memory_guard.RESTART_MODELS`; default is #9 (Gemini).
# Other instances hold the owner's personal logins; do not add them here.
MEM_GUARD_RESTART_INSTANCES = frozenset(
    int(x) for x in os.getenv("SF_CLUSTER_MEM_GUARD_RESTART", "9").split(",") if x.strip().isdigit())

# State file (interval, daily count, block); survives cluster restarts. Empty = in memory only.
MEM_GUARD_STATE_FILE = os.getenv("SF_CLUSTER_MEM_GUARD_STATE",
                                 "/var/lib/ai-gateway/cluster/memory_guard.json")

# --- Image generation ---------------------------------------------------------

# Maximum images returned per request
MAX_IMAGES_PER_REQUEST = int(os.getenv("SF_CLUSTER_MAX_IMAGES", "4"))

# Image generation takes much longer than text: separate, longer timeout. Per account attempt.
# 2026-12-20 (owner: browser accounts first, but faster): 180 -> 70. A hung Gemini tab held an Image
# Pro request 177 s and left no time for the ChatGPT or Qwen accounts; most pictures finish in 25-60 s.
IMAGE_REQUEST_TIMEOUT = int(os.getenv("SF_CLUSTER_IMAGE_TIMEOUT", "70"))
# Video (Flow): one 8 s clip renders in ~45-60 s; the timeout covers a slow queue on Google's side.
VIDEO_REQUEST_TIMEOUT = int(os.getenv("SF_CLUSTER_VIDEO_TIMEOUT", "300"))
# How long a request waits for a free Flow tab before 503 (clips are sequential per tab).
VIDEO_QUEUE_WAIT = int(os.getenv("SF_CLUSTER_VIDEO_QUEUE_WAIT", "120"))
# A clip waits at most this long for a chat answer already running in its browser's other tab
# (server._hold_browser); a chat answer takes well under this.
VIDEO_SIBLING_WAIT = int(os.getenv("SF_CLUSTER_VIDEO_SIBLING_WAIT", "150"))
# An account whose daily Flow credits ran out rests this long (they refresh once a day).
VIDEO_QUOTA_COOLDOWN = int(os.getenv("SF_CLUSTER_VIDEO_QUOTA_COOLDOWN", str(6 * 3600)))
# Which of Flow's models draws a clip, by the name its agent knows. "flow-pro" takes the better and dearer
# one (owner's call 2026-12-22): 8 s cost about 24 of an account's 50 daily credits, the plain clip 10.
VIDEO_MODEL = os.getenv("SF_CLUSTER_VIDEO_MODEL", "Veo 3.1 Lite")
VIDEO_PRO_MODEL = os.getenv("SF_CLUSTER_VIDEO_PRO_MODEL", "Omni 1.2 Flash")
# Reserve for the owner's own clips when no Flow account can draw one (adapters/leonardo_adapter.py): the port
# of the one browser signed in there, 0 = off. Used only for requests that carry `reserve` (server._reserve_clip).
# A new environment variable needs a new container, which restarts every signed-in browser, so the port may also
# be written to a file that is read when the cluster program starts.
def _port_from_file(path: str) -> int:
    try:
        with open(path) as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


LEONARDO_PORT = int(os.getenv("SF_CLUSTER_LEONARDO_PORT", "0")) or _port_from_file(
    os.getenv("SF_CLUSTER_LEONARDO_PORT_FILE", "/data/state/leonardo_port"))
# The next reserve for the owner's text clips (adapters/dreamina_adapter.py): the file that holds the owner's grant.
# No file = off. Written once when the owner approves access, renewed by the adapter; never in the repository.
DREAMINA_FILE = os.getenv("SF_CLUSTER_DREAMINA_FILE", "/data/state/dreamina.json")
# "flow-pro": clips are motion-interpolated to this frame rate (cluster/video_post.py)
VIDEO_PRO_FPS = int(os.getenv("SF_CLUSTER_VIDEO_PRO_FPS", "48"))
VIDEO_POST_THREADS = int(os.getenv("SF_CLUSTER_VIDEO_POST_THREADS", "5"))    # cores for one clip
VIDEO_POST_TIMEOUT = int(os.getenv("SF_CLUSTER_VIDEO_POST_TIMEOUT", "240"))
FFMPEG_BIN = os.getenv("SF_CLUSTER_FFMPEG", "/opt/ffmpeg/ffmpeg")
# Every browser holding a Gemini tab also keeps one Flow tab (video). Chrome does not restore tabs
# opened over CDP after a restart, so the scan reopens it (at most once per FLOW_TAB_OPEN_INTERVAL).
FLOW_TABS_ENABLED = os.getenv("SF_CLUSTER_FLOW_TABS", "1") == "1"
FLOW_TAB_OPEN_INTERVAL = int(os.getenv("SF_CLUSTER_FLOW_TAB_INTERVAL", "300"))
IMAGE_POLL_INTERVAL = float(os.getenv("SF_CLUSTER_IMAGE_POLL", "0.5"))


# How long to wait for text in an image response. Short, because the answer is
# mostly the image and a long wait slows the whole request down.
# Measured: once the image arrives the model is done, and any text is read at once;
# with a 12 s limit an image-only answer wasted 13 s waiting.
IMAGE_TEXT_TIMEOUT = int(os.getenv("SF_CLUSTER_IMAGE_TEXT_TIMEOUT", "3"))
# If the model finished with a text answer while an image was expected (a refusal),
# stop waiting after this many seconds. Covers the pause before generation starts.
IMAGE_IDLE_GRACE = int(os.getenv("SF_CLUSTER_IMAGE_IDLE_GRACE", "40"))
# A refusal is caught before IMAGE_IDLE_GRACE when the finished, image-less text answer holds
# for IMAGE_REFUSAL_SETTLE seconds, checked from IMAGE_REFUSAL_MIN on. MEASURED 2026-12-04: a
# refused Gemini edit ended ~43 s after dispatch, most of it the 40 s grace; with two accounts
# tried a refusal cost ~90 s. A picture that is coming shows its placeholder at once, so a text
# answer with no placeholder for 6 s is final.
IMAGE_REFUSAL_MIN = float(os.getenv("SF_CLUSTER_IMAGE_REFUSAL_MIN", "10"))
IMAGE_REFUSAL_SETTLE = float(os.getenv("SF_CLUSTER_IMAGE_REFUSAL_SETTLE", "6"))
# How many accounts may refuse one image request before the refusal is final.
# MEASURED 2026-12-04: one Gemini account refused 12 of 12 photo edits in a day while
# another drew 11 of 12; a refusal can belong to the account, not the request. A
# second account is tried once; two refusals mean the request itself is refused.
IMAGE_REFUSAL_TRIES = int(os.getenv("SF_CLUSTER_IMAGE_REFUSAL_TRIES", "2"))
# An account whose picture requests fail this many times in a row (timeout or empty answer) is
# parked like one that refuses pictures (picked last) for IMAGE_STUCK_COOLDOWN seconds; chat is not affected.
# 2026-12-06: one Gemini account (an unrecognised daily limit) failed every Image Pro edit of the
# day and cost each user about three minutes before the error.
IMAGE_FAIL_STREAK = int(os.getenv("SF_CLUSTER_IMAGE_FAIL_STREAK", "2"))
IMAGE_STUCK_COOLDOWN = int(os.getenv("SF_CLUSTER_IMAGE_STUCK_COOLDOWN", "3600"))
# A picture attempt is not started with less than this many seconds of the request left: it could
# only time out (images take 25-145 s).
IMAGE_MIN_ATTEMPT_SECONDS = int(os.getenv("SF_CLUSTER_IMAGE_MIN_ATTEMPT_SECONDS", "30"))
# An account that refused this many requests that another account then drew is kept
# out of image work for IMAGE_PARK_SECONDS (it still answers chat).
IMAGE_PARK_AFTER = int(os.getenv("SF_CLUSTER_IMAGE_PARK_AFTER", "2"))
IMAGE_PARK_SECONDS = int(os.getenv("SF_CLUSTER_IMAGE_PARK_SECONDS", "21600"))
# Cost of one generated/edited image in output tokens (a medium-quality 1024x1024 image
# is ~1000 tokens at OpenAI). The base64 length is not billed.
IMAGE_OUTPUT_TOKENS = int(os.getenv("SF_CLUSTER_IMAGE_OUTPUT_TOKENS", "1000"))
# Reasoning effort used for image requests (when the client sets none): a separate
# tool draws the image anyway, so reasoning only lengthens the wait.
IMAGE_EFFORT = os.getenv("SF_CLUSTER_IMAGE_EFFORT", "none")

# --- Response cache -----------------------------------------------------------

# Whether the cache is enabled. Each request takes 8-40 seconds in a real browser,
# so serving repeats from the cache noticeably saves server load and the
# provider's daily quota.
CACHE_ENABLED = os.getenv("SF_CLUSTER_CACHE", "1") not in ("0", "false", "no")

# Entry lifetime (seconds). Default 1 hour: AI answers do not go stale quickly,
# but questions like "what is today's date" should not be kept long.
CACHE_TTL = float(os.getenv("SF_CLUSTER_CACHE_TTL", "3600"))

# Maximum number of cache entries (evicted LRU)
CACHE_MAX_ENTRIES = int(os.getenv("SF_CLUSTER_CACHE_MAX", "500"))

# Maximum size of one entry, so base64 images do not flood the cache
CACHE_MAX_ENTRY_BYTES = int(os.getenv("SF_CLUSTER_CACHE_MAX_ENTRY", str(2 * 1024 * 1024)))

# --- Account protection (anti-bot) -------------------------------------------
#
# PRINCIPLE: do not affect quality. These limits only kick in when requests come
# VERY fast; under normal load no delay is added.

# Minimum gap between requests of one worker (account), in seconds.
# Softens robot-like back-to-back bursts. If the previous request finished
# longer ago than this, there is NO wait.
MIN_REQUEST_GAP = float(os.getenv("SF_CLUSTER_MIN_REQUEST_GAP", "3.0"))

# Parallel tabs on one account (owner's call, 2026-10-25). By default every tab of an
# account waits for its siblings: one account, one request at a time. Accounts are
# scarce and opencode prompts only fit qwen (2 accounts), so for the models listed
# here a second tab is opened per account and may answer IN PARALLEL — with two
# safeguards, because qwen's captcha follows request DENSITY:
#   * a send on an account whose other tab is still answering waits until
#     PARALLEL_SEND_GAP seconds after that account's previous send;
#   * a captcha on the account switches it back to one request at a time for
#     PARALLEL_BACKOFF seconds (the extra tab then only pre-opens chats, as before).
# Empty list or PARALLEL_TABS=1 turns the mode off.
PARALLEL_TAB_MODELS = frozenset(
    m.strip().lower() for m in os.getenv("SF_CLUSTER_PARALLEL_TAB_MODELS", "qwen").split(",") if m.strip())
PARALLEL_TABS = int(os.getenv("SF_CLUSTER_PARALLEL_TABS", "2"))
PARALLEL_SEND_GAP = float(os.getenv("SF_CLUSTER_PARALLEL_SEND_GAP", "30"))
PARALLEL_BACKOFF = int(os.getenv("SF_CLUSTER_PARALLEL_BACKOFF", str(6 * 3600)))
# A missing tab is opened at most this often per browser (no tab storm if it fails)
PARALLEL_TAB_OPEN_INTERVAL = int(os.getenv("SF_CLUSTER_PARALLEL_TAB_OPEN_INTERVAL", "300"))

# Random extra added to the gap (0..JITTER seconds); a perfectly constant
# interval is itself a machine fingerprint.
REQUEST_JITTER = float(os.getenv("SF_CLUSTER_REQUEST_JITTER", "1.5"))

# Maximum requests per hour from one account. When reached, the worker rests
# and the balancer moves to another, so the account does not look like a
# "farm". Deliberately high so it does not get in the way of normal use.
MAX_REQUESTS_PER_HOUR = int(os.getenv("SF_CLUSTER_MAX_RPH", "150"))

# --- Structured reasoning (YAML) ----------------------------------------------

# For hard questions, ask the model for a short plan first, then the answer.
# Only the answer goes to the user (the plan stays internal).
REASONING_YAML = os.getenv("SF_CLUSTER_REASONING_YAML", "1") not in ("0", "false", "no")

# Applied to questions longer than this even without complexity hints
REASONING_MIN_CHARS = int(os.getenv("SF_CLUSTER_REASONING_MIN_CHARS", "180"))

# --- Answer polling speed -----------------------------------------------------

# How often the DOM is read. Measurements showed 81-96% of request time goes to
# this loop, so the interval was cut down from 1 second.
# Too small a value overloads the browser; 0.3-0.5 is a good range.
POLL_INTERVAL = float(os.getenv("SF_CLUSTER_POLL_INTERVAL", "0.35"))
# First look at the answer this soon after sending (live streaming shows the first words
# early). The "answer finished" decision still waits for the adapter's initial delay, so a
# placeholder shown before the provider's stop button appears is never taken as the answer.
POLL_FIRST_DELAY = float(os.getenv("SF_CLUSTER_POLL_FIRST_DELAY", "0.3"))

# Live streaming: for stream=true requests without tools / JSON format / images the text is
# sent to the client while the provider is still writing it (instead of all at the end).
# Such requests skip the structured-reasoning template (its answer part cannot be streamed).
LIVE_STREAM = os.getenv("SF_CLUSTER_LIVE_STREAM", "1") not in ("0", "false", "no")
# Nothing is sent until the text is this long and is not a service message (quota, login...)
LIVE_STREAM_HOLD_CHARS = int(os.getenv("SF_CLUSTER_LIVE_STREAM_HOLD", "80"))
# The newest characters are held back: the page may still re-render them (markdown, code labels)
LIVE_STREAM_TAIL_CHARS = int(os.getenv("SF_CLUSTER_LIVE_STREAM_TAIL", "60"))

# --- Per-port model map -------------------------------------------------------

# Normally the model is detected from the domain in the URL. But one domain can
# run in two modes: chatgpt.com opens both logged in and anonymous, with
# completely different UIs. In that case the model is set explicitly per port;
# otherwise the logged-in adapter would be applied to the anonymous tab and the
# request would fail.
#
# Format: "9225:chatgptanon,9226:other"
# NOTE: `chatgptanon` is currently OFF (empty default).
# Logged-out chatgpt.com technically answers text, but its page has no stable
# markers: class names are obfuscated, messages lack the
# `data-message-author-role` attribute, and the login prompt and cookie banner
# keep getting in the way. In measurements the answer could not be read
# reliably, so it was not shipped to production.
# To enable: SF_CLUSTER_PORT_MODELS=9225:chatgptanon
PORT_MODEL_OVERRIDE: dict[int, str] = {}
for _pair in os.getenv("SF_CLUSTER_PORT_MODELS", "").split(","):
    _pair = _pair.strip()
    if ":" not in _pair:
        continue
    _port, _name = _pair.split(":", 1)
    try:
        PORT_MODEL_OVERRIDE[int(_port.strip())] = _name.strip()
    except ValueError:
        pass

# On Qwen every request runs in a temporary chat (`?temporary-chat=true`), so
# chats are not saved to history. "0" = old mode (plain new chat + background cleanup).
QWEN_TEMPORARY_CHAT = os.getenv("SF_CLUSTER_QWEN_TEMPORARY", "1") not in ("0", "false", "no")

# Switch to a fallback model when Qwen reports "high demand". On/off is an admin
# setting (`cluster_fallback_enabled`); the gateway sends it with every request as
# `sf_allow_fallback`. Only the model names and the "sticky" period live here.
QWEN_PRIMARY_MODEL = os.getenv("SF_CLUSTER_QWEN_MODEL", "Qwen3.7-Plus")
QWEN_FALLBACK_MODEL = os.getenv("SF_CLUSTER_QWEN_FALLBACK_MODEL", "Qwen3.8-Max")

# Gemini's mode picker, the same idea. The name is the one the menu shows on its first
# line ("3.6 Flash", "3.1 Pro", "4 Argon"); the line under it is translated, the name is
# not. Empty (the default) leaves whatever the account already has selected, which is
# what an account without a paid plan needs - it is only offered "Auto" and a couple of
# models, so asking for one it does not have sends the request to another instance.
GEMINI_MODEL = os.getenv("SF_CLUSTER_GEMINI_MODEL", "").strip()
GEMINI_FALLBACK_MODEL = os.getenv("SF_CLUSTER_GEMINI_FALLBACK_MODEL", "").strip()
# After the primary model reports "high demand", requests go straight to the fallback for this many seconds
FALLBACK_STICKY_SECONDS = int(os.getenv("SF_CLUSTER_FALLBACK_STICKY", "60"))

# ChatGPT reasoning effort (a 0..2 slider on Plus). The level is stored per ACCOUNT,
# so a request without an explicit level is always reset to this default; otherwise one
# client's "high" would carry over to the next client. "" = leave the slider alone.
CHATGPT_DEFAULT_EFFORT = os.getenv("SF_CLUSTER_CHATGPT_EFFORT", "medium")

# When a provider bot check (captcha/slider) appears, the worker rests this many seconds
# and the operator is notified. The check is DELIBERATELY not solved automatically or
# "made to disappear" by reloading; that would be circumventing the provider's protection.
CHALLENGE_COOLDOWN = int(os.getenv("SF_CLUSTER_CHALLENGE_COOLDOWN", "1200"))
# When a captcha appears: pause this many seconds, then reload ONCE without cache (owner's
# decision). If the captcha persists, there is no reload loop: the worker rests and the
# operator is notified. Sliders are never solved automatically.
CHALLENGE_RELOAD_PAUSE = float(os.getenv("SF_CLUSTER_CHALLENGE_RELOAD_PAUSE", "20"))

# SPEED: when a worker is idle after an answer, a clean chat is pre-opened for the next request
# (saves Qwen ~6 s, ChatGPT ~2.5 s, DeepSeek ~1.3 s). The next request uses the page only if the
# adapter STRICTLY confirms it with `is_fresh_chat`; otherwise it opens a new chat as usual.
PREWARM_ENABLED = os.getenv("SF_CLUSTER_PREWARM", "1") not in ("0", "false", "no")

# How long a page may take to show an empty chat after "new chat" before it is loaded afresh
# (pool._require_clean_chat)
CLEAN_CHAT_WAIT = float(os.getenv("SF_CLUSTER_CLEAN_CHAT_WAIT", "3"))
PREWARM_MAX_AGE = int(os.getenv("SF_CLUSTER_PREWARM_MAX_AGE", "600"))
