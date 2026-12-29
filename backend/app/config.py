"""Configuration. Everything comes from SF_-prefixed environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import branding


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    # PostgreSQL: the URL carries no password (safe even if logged); the password is a separate variable.
    # Example: postgresql://ai_gateway_app@127.0.0.1:5433/ai_gateway
    database_url: str = field(default_factory=lambda: os.getenv("SF_DATABASE_URL", "postgresql:///ai_gateway"))
    database_password: str | None = field(default_factory=lambda: os.getenv("SF_DATABASE_PASSWORD") or None, repr=False)
    db_pool_max: int = field(default_factory=lambda: int(os.getenv("SF_DB_POOL_MAX", "10")))
    # Dev/test only: the app role creates the schema itself. 0 in prod — the schema comes from `app.dbadmin migrate`.
    db_auto_migrate: bool = field(default_factory=lambda: _bool("SF_DB_AUTO_MIGRATE", False))
    db_app_role: str | None = field(default_factory=lambda: os.getenv("SF_DB_APP_ROLE") or None)
    upstream_url: str = field(default_factory=lambda: os.getenv("SF_UPSTREAM_URL", "http://127.0.0.1:11434").rstrip("/"))
    cookie_secure: bool = field(default_factory=lambda: _bool("SF_COOKIE_SECURE", True))
    session_days: int = field(default_factory=lambda: int(os.getenv("SF_SESSION_DAYS", "14")))
    # Concurrent requests to the local model (sized for a single GPU).
    max_concurrent: int = field(default_factory=lambda: int(os.getenv("SF_MAX_CONCURRENT", "2")))
    queue_wait_seconds: int = field(default_factory=lambda: int(os.getenv("SF_QUEUE_WAIT", "90")))
    per_key_concurrent: int = field(default_factory=lambda: int(os.getenv("SF_PER_KEY_CONCURRENT", "10")))
    upstream_read_timeout: int = field(default_factory=lambda: int(os.getenv("SF_UPSTREAM_TIMEOUT", "300")))   # non-streaming request: time to wait for the answer
    stream_idle_timeout: int = field(default_factory=lambda: int(os.getenv("SF_STREAM_IDLE", "90")))        # stream: aborted after this many seconds without data
    # Overall stream duration limit. 600 s cut long Claude Code answers (a big file written in one turn);
    # loops and silence have their own guards (loops.py, stream_idle_timeout). 2026-12-08: 1800.
    max_stream_seconds: int = field(default_factory=lambda: int(os.getenv("SF_MAX_STREAM", "1800")))
    # OR / pool / external streams: how long the gateway holds the response headers waiting for the
    # model's first output, so a stream that fails before it can still go to the fallback (gateway.py).
    first_output_wait: int = field(default_factory=lambda: int(os.getenv("SF_FIRST_OUTPUT_WAIT", "180")))
    # Image Pro on the browser cluster (Gemini, then ChatGPT, then Qwen accounts): past this many
    # seconds the cluster's attempt is given up and the fast backup draws instead (2026-12-20: a
    # hung Gemini tab held a picture 204 s before the backup drew it in 13 s).
    image_pro_cluster_timeout: int = field(default_factory=lambda: int(os.getenv("SF_IMAGE_PRO_CLUSTER_TIMEOUT", "150")))
    # Opt in by concrete upstream route, e.g. provider:model. Empty keeps the
    # adapter neutral and still measures cache tokens reported automatically.
    prompt_cache_openai_routes: frozenset[str] = field(default_factory=lambda: frozenset(
        part.strip() for part in os.getenv("SF_PROMPT_CACHE_OPENAI_ROUTES", "").split(",") if part.strip()))
    prompt_cache_anthropic_routes: frozenset[str] = field(default_factory=lambda: frozenset(
        part.strip() for part in os.getenv("SF_PROMPT_CACHE_ANTHROPIC_ROUTES", "").split(",") if part.strip()))
    playground_image_workers: int = field(default_factory=lambda: max(1, int(os.getenv("SF_PLAYGROUND_IMAGE_WORKERS", "2"))))
    local_reasoning_seconds: int = field(default_factory=lambda: int(os.getenv("SF_LOCAL_REASONING_SECONDS", "90")))
    local_generation_seconds: int = field(default_factory=lambda: int(os.getenv("SF_LOCAL_GENERATION_SECONDS", "180")))
    max_body_bytes: int = field(default_factory=lambda: int(os.getenv("SF_MAX_BODY", str(2 * 1024 * 1024))))
    # Higher limit for requests with image/file attachments: base64 encoding
    # grows the file ~1.37x, so the normal limit is not enough.
    # Applies only to requests with multimodal parts (plain text keeps
    # max_body_bytes) — so large bodies cannot be used for DoS.
    max_multimodal_bytes: int = field(default_factory=lambda: int(os.getenv("SF_MAX_MULTIMODAL_BODY", str(24 * 1024 * 1024))))
    static_dir: str | None = field(default_factory=lambda: os.getenv("SF_STATIC_DIR") or None)
    monitor_enabled: bool = field(default_factory=lambda: _bool("SF_MONITOR", True))
    probe_interval: int = field(default_factory=lambda: int(os.getenv("SF_PROBE_INTERVAL", "30")))
    # External requests are network-bound; align gateway capacity with the per-key limit.
    ext_concurrent: int = field(default_factory=lambda: int(os.getenv("SF_EXT_CONCURRENT", "10")))
    cluster_concurrent: int = field(default_factory=lambda: int(os.getenv("SF_CLUSTER_CONCURRENT", "8")))
    # Google reCAPTCHA v3 (captcha). Keys live here (/etc/ai-gateway.env) or in admin
    # settings; the environment wins. SF_CAPTCHA=0 is the emergency switch, so that admins can
    # still log in if Google is down (change it and restart the service).
    captcha_enabled: bool = field(default_factory=lambda: _bool("SF_CAPTCHA", True))
    recaptcha_site_key: str = field(default_factory=lambda: os.getenv("SF_RECAPTCHA_SITE_KEY", "").strip())
    recaptcha_secret: str = field(default_factory=lambda: os.getenv("SF_RECAPTCHA_SECRET", "").strip(), repr=False)
    # Admin panel VNC: the backend itself connects to x11vnc (127.0.0.1 only) and enters the
    # VNC password ITSELF — the password is never sent to the browser. Empty password = VNC off.
    vnc_host: str = field(default_factory=lambda: os.getenv("SF_VNC_HOST", "127.0.0.1"))
    vnc_port: int = field(default_factory=lambda: int(os.getenv("SF_VNC_PORT", "5900")))
    vnc_password: str = field(default_factory=lambda: os.getenv("SF_VNC_PASSWORD", ""), repr=False)


# Defaults for the `settings` table in the database (changed from the admin panel).
DEFAULT_SETTINGS: dict[str, str] = {
    "registration_open": "0",       # 1 = anyone can sign up
    "signup_bonus_micro": "0",      # signup bonus for new users (micro-UZS)
    "default_rpm": "30",            # requests per minute per key
    # Daily token allowance (Tashkent time) on free models for users without a deposit (0 = unlimited).
    # Comma-separated models; their usage counts against one shared limit.
    "free_daily_token_limit": "250000",
    "free_daily_limit_models": "",
    # --- Abuse limits (changed from the admin panel) ---
    "max_accounts_per_ip": "4",      # accounts per IP (0 = unlimited)
    "bonus_once_per_ip": "1",        # signup bonus once per IP
    "inactive_account_days": "5",    # archive sign-ups with no activity for this many days ("0" = off)
    "ip_rpm": "90",                  # requests per minute per IP
    "key_max_ips_per_hour": "6",     # a key used from this many distinct IPs counts as shared
    "shared_key_rpm": "12",          # reduced rate for a shared key
    # Temporarily unreliable models: they stay listed but are shown to users
    # as "under maintenance". Comma-separated IDs.
    "maintenance_models": "",
    # Models never switched off automatically when their requests keep failing (app/model_gate.py).
    # Comma-separated IDs; "*" turns the automatic switch-off off for every model.
    "auto_disable_exempt": "",
    # Fallback model inside the provider (currently Qwen): when the primary model says "high demand",
    # the request runs on the fallback and the response carries gateway.fallback_model. "1" = enabled.
    "cluster_fallback_enabled": "0",
    # Fast path: trivial messages to web-chat models are answered by the fast GPU model (app/fastpath.py)
    "fastpath_enabled": "1",
    "fastpath_model": "qwen3:14b",
    # When legacy model names (model-1.0 … 4.0) are retired (YYYY-MM-DD). Empty = no date announced:
    # responses carry only X-SF-Replacement, no Deprecation/Sunset (app/directions.py).
    "legacy_models_sunset": "",
    # The public status page counts from this date (YYYY-MM-DD, Tashkent): outages during the
    # pre-launch build/test period are not part of the service history.
    "status_public_since": "2026-10-20",
    "default_max_tokens": "4096",   # when max_tokens is not given
    "max_max_tokens": "16384",      # upper bound for max_tokens
    # Real Claude rows (not the -zaxira stand-ins) answer up to this many tokens (2026-12-04: Claude
    # Desktop writing one HTML file with the Write tool hit 16384 after 175 s and got a cut-off call).
    "claude_max_tokens": "32000",
    "claude_agent_max_tokens": "64000",
    "agent_max_tokens": "32768",    # GPT 5/6 and Kimi Code routes that support long tool outputs
    # Normal Claude effort ceiling ("" = the client's choice). A CLI that
    # expressly asks for high can use it.
    "claude_effort_cap": "low",
    # An explicit high/xhigh/max (Claude Desktop "High"/"Extra") is sent at this level instead.
    "claude_effort_high_cap": "medium",
    # OR providers that serve the same Claude model: a Claude row's own `-zaxira` stand-in on one of
    # these takes its turn before Kimi (comma-separated prefixes).
    "claude_own_standin_prefixes": "kiro/",
    # % of ALL Claude requests that go to that own stand-in (not Kiro); the rest of the
    # claude_kimi_share goes to Kimi. 100 = the whole leaving share.
    "claude_own_share": "100",
    # "1" when the claude_kimi_web_model lane can call tools, so agent turns take it too.
    "claude_kimi_web_tools": "0",
    "min_topup_micro": "10000000000",  # 10 000 UZS
    # Catalog pricing (app/fx.py). Models carry a reference price in micro-USD;
    # what a client pays is that price times `price_ref_pct` at `fx_usd_uzs`.
    "price_ref_pct": "50",          # % of the reference price a client pays
    "fx_usd_uzs": "",               # last accepted USD rate, micro-UZS per USD; "" = never fetched
    "fx_usd_date": "",              # the bank's own date for that rate (DD.MM.YYYY)
    "default_reasoning_effort": "low",   # when neither the request nor the key sets it: none|low|medium|high; "" = the model decides
    "external_base_url": "",  # external provider (OpenAI-compatible)
    "external_api_key": "",         # external provider key (write-only, never returned)
    # A second account of the same source for pictures and clips only (owner's call 2026-12-07): used
    # when the first refuses with a quota/auth/server error. Key write-only, never returned.
    "external_backup_base_url": "",
    "external_backup_api_key": "",
    # Last reserve for clips (app/video_reserve.py); empty = off. Write-only, never returned.
    "video_reserve_key": "",
    # The picture model on a free daily allowance (app/image_free.py): account id and key (write-only)
    "image_free_account": "",
    "image_free_key": "",
    # Key pool (provider "pool"): an OpenAI-compatible service on the gateway's own
    # Docker network that spreads requests over several upstream API keys. Separate
    # from "external", which the answer verifier (refine) uses.
    "pool_base_url": "http://gemini-pool:8088/v1",
    "pool_api_key": "",             # bearer token the pool expects (write-only, never returned)
    "omni_base_url": "",             # OmniRoute, e.g. http://front-tunnel:20128/v1; "" = omni models answer 503
    "omni_api_key": "",              # an OmniRoute API key (write-only, never returned)
    # The last-resort source (provider "external", a small prepaid plan, owner's call 2026-11-29)
    # answers only after this many requests for a model have failed (busy, 429, 5xx) within
    # the window, so one hiccup never spends its credit. capacity.last_resort_allowed.
    "last_resort_failures": "3",
    "last_resort_window": "300",       # seconds
    "omni_spill_model": "omni-zaxira",   # hidden OmniRoute row (shared traffic, overflow, failures); "" = off
    "omni_share": "50",              # % of browser-model chat requests OmniRoute answers (round-robin); 0 = none
    "omni_manage_key": "",           # OR key with `manage` scope: admin status only (write-only, never returned)
    "omni_cover_local": "1",
    "omni_big_prompt_tokens": "6000",  # chat prompts at least this big go to OR first (BK takes ~30 s on them); 0 = off
    "omni_image_model": "omni-rasm",   # hidden OR row for pictures (its upstream is OR's image model); "" = off
    # The owner's subscription behind OR (2026-12-29) draws pictures and clips: first until the day named
    # here (Tashkent time, that day not included), after it only when the usual sources could not draw.
    "omni_image_backup": "omni-rasm-2",   # hidden OR row for pictures; "" = off
    "omni_video_model": "",               # OR's clip model (app/video_omni.py); "" = off
    "omni_media_first_until": "",         # YYYY-MM-DD; "" = a backup only
    # Claude family (owner's call 2026-12-01): the Claude subscription behind OR must not carry
    # much traffic. A hidden Kimi row answers `claude_kimi_share` % of Claude requests, and every
    # request once the subscription has answered `claude_real_hourly_cap` within the last hour.
    # Instances (owner's call 2026-12-03): Flow's first-run screens and plain notices are clicked
    # through by the cluster itself before the owner is told (cluster/autofix.py). A sign-in, bot
    # check or restriction is never touched. The model answers only screens the rules do not know.
    "instance_autofix": "1",
    "autofix_model": "claude-haiku-5-5",
    "claude_kimi_model": "claude-kimi-zaxira",  # hidden OR row (upstream Kimi Code); "" = off
    "claude_kimi_share": "70",                 # % of Claude requests Kimi answers (round-robin)
    # Of the Kimi turns, this % goes to a second hidden row on Kimi Web (owner's call 2026-12-03:
    # the reserve rested on one Kimi Code account). Requests with tools stay on Kimi Code.
    "claude_kimi_web_model": "claude-kimiweb-zaxira",  # hidden OR row (upstream Kimi Web); "" = off
    "claude_kimi_web_share": "30",
    "claude_real_hourly_cap": "30",            # Claude-subscription answers per hour; 0 = no cap
    # Kimi thinks ~1200 tokens by default (~30 s at 40 tok/s); "low" cut a measured answer from
    # 30 s to 14 s with the same answer length (2026-12-03). Sent only when the client set no level;
    # "none" is rejected upstream (400). "" = leave Kimi at its own default.
    "claude_kimi_reasoning": "low",
    "omni_image_share": "50",          # % of 1K picture requests OR draws (round-robin); 0 = only overflow/failures         # 1 = a failed local (private) model answers from OmniRoute; 0 = the error passes
    "pool_spill_model": "gemini-zaxira",   # pool model that takes requests when the browser model has no free tab; "" = off
    "refiner_model": "",  # verifier model (name at the external provider)
    "refine_timeout": "15",         # max verification time (seconds); the draft is returned after that
    "free_mode": "0",               # 1 = free mode: nothing is charged, balance/pricing sections are hidden
    "payment_info": "",             # payment instructions shown to users (text)
    "alert_telegram_token": "",     # Telegram bot token (write-only, never returned)
    "alert_telegram_chat_id": "",   # chat that receives alerts
    "last_daily_report": "",        # date of the last daily report (YYYY-MM-DD)
    "cluster_base_url": "http://127.0.0.1:8800/v1",  # AI cluster gateway (browser-based providers)
    "cluster_api_key": "",          # Bearer token for the cluster (write-only, never returned)
    # Video clips generated at once across the gateway (/v1/videos, app/videos.py). A clip keeps
    # a cluster browser busy for minutes; the rest wait in the queue. 0 = queue only, none start.
    "video_max_concurrent": "2",
    # Chat models' video tools (app/media_tools.py): offered when the user asks for a video or an
    # animation. "0" = off. generate_video queues a clip of `chat_video_model` (pro: `chat_video_pro_model`),
    # billed as /v1/videos; render_motion_video needs the motion renderer (docker-compose.motion.yml).
    "chat_media_tools": "1",
    "chat_video_model": "sable-video",
    "chat_video_pro_model": "sable-video-pro",
    # Speech accounts for the sound of motion videos (app/voice.py): one or more keys, asked in order.
    # Write-only, never returned; empty = motion videos are silent.
    "voice_keys": "",
    # The code sandbox (docker/sandbox): whose chats may run a model's Python program to make a video.
    # "owner" = admin accounts only, "all" = everyone, "0" = nobody.
    "chat_code_sandbox": "owner",
    "motion_base_url": "",          # e.g. http://motion:8090; "" = render_motion_video is not offered
    # --- Google and Telegram login ---
    # Public site URL: the redirect_uri sent to Google is built from it, so it
    # must match the URL in the Google console exactly. When empty it is taken
    # from the request itself (unreliable behind nginx, so setting it
    # explicitly is recommended).
    # Empty by default: this row is seeded into the database once and then wins over the
    # environment, so a value copied from SF_API_URL here froze an old domain into referral,
    # reset and Google links. oauth.site_url() falls back to SF_SITE_URL, then SF_API_URL.
    "site_base_url": "",
    "google_client_id": "",         # empty = no Google button
    "google_client_secret": "",     # write-only, never returned
    # The Telegram button is off ON PURPOSE: for the widget to work the domain MUST be
    # linked to the bot via BotFather's `/setdomain`, which code cannot verify.
    # If it is not linked, the button shows "Bot domain invalid" instead —
    # so the admin enables it manually.
    "telegram_login_enabled": "0",
    "telegram_login_bot": "",       # bot username; resolved via getMe when empty
    # A SEPARATE bot token for login. It need not be the alert bot, and better
    # is not: the Telegram login dialog shows the bot's NAME to the user, and a
    # personal ops bot looks odd for a product. Empty = no Telegram login, no reset links and no
    # support replies in Telegram: the alert bot is never used for users.
    "telegram_login_token": "",     # write-only, never returned
    # --- Captcha (Google reCAPTCHA v3): login, signup, password reset ---
    # Works only when both keys are set (SF_RECAPTCHA_* in the environment wins). No keys = no captcha.
    "captcha_enabled": "1",         # 0 = off even when keys are set
    "recaptcha_site_key": "",       # public key (sent to the browser)
    "recaptcha_secret": "",         # write-only, never returned
    "captcha_min_score": "0.5",     # reject when Google's score is below this (0.0 bot … 1.0 human)
    # Accept tokens only from these domains (comma-separated; empty = not checked)
    "captcha_hostnames": branding.hostnames(),
    # Captcha on login: 0 = always; N = after N failed attempts per IP or email within
    # 15 minutes. Signup and password reset always require it.
    "captcha_login_after_fails": "0",
    # --- Email codes at sign-in (mailer.py, login_guard.py) ---
    # A password sign-in after this many days without signing in asks for a code sent to the
    # account's email, also when two-step sign-in is off. 0 = never. The check runs only once
    # the mail sender below is set up.
    "login_email_after_days": "3",
    # Outgoing mail (SMTP). For Gmail: smtp.gmail.com, port 587, the Gmail address as the
    # user and an App Password (Google account > Security > App passwords) as the password.
    "smtp_host": "smtp.gmail.com",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_password": "",             # write-only, never returned
    "smtp_from": "",                 # empty = smtp_user
    # --- Referral program (referral.py) ---
    # The referrer gets this percentage of every deposit by an invited user (decimals allowed: "2.5").
    "referral_enabled": "1",        # 0 = program paused: no new referral links and no rewards
    "referral_percent": "5",
    # --- Top-up requests in Telegram (topup_telegram.py) ---
    # Messages go through the login bot (telegram_login_token); button presses arrive via webhook.
    "topup_tg_enabled": "0",
    "topup_tg_chat_id": "",          # empty = alert_telegram_chat_id
    "topup_tg_admin_ids": "",        # Telegram user_ids allowed to press the buttons (comma-separated); empty = the private chat owner
    "topup_tg_webhook_secret": "",   # X-Telegram-Bot-Api-Secret-Token; generated when the webhook is set, never returned
}
