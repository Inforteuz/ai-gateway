"""Models that keep failing are switched off for a while and come back on their own (app/model_gate.py).

Main case (2026-12-02): the video models run on browser accounts that cannot render clips right
now; every clip failed after a wait while the catalog still offered them.
"""
import json
import secrets
import time

import pytest

from app import model_gate
from .conftest import CHAT, SOM, add_key, add_model, add_user, bearer
from .test_videos import BODY, cluster  # noqa: F401  (fixture)

H = 3600


@pytest.fixture(autouse=True)
def fresh_cache():
    model_gate.forget()
    yield
    model_gate.forget()


def outcome(env, model, status, ago, *, error=None, uid=None):
    """One finished request in usage_logs, `ago` seconds in the past."""
    uid = uid or env.db.one("SELECT id FROM users ORDER BY id LIMIT 1")["id"]
    with env.db.tx() as c:
        c.execute("INSERT INTO usage_logs(request_id, user_id, model, endpoint, status_code, error, created_at) "
                  "VALUES (?,?,?,?,?,?,?)",
                  ("req_" + secrets.token_hex(6), uid, model, "videos", status, error, int(time.time()) - ago))


def row(env, mid):
    return env.db.one("SELECT * FROM models WHERE id=?", (mid,))


def state(env, mid):
    model_gate.forget()
    return model_gate.compute(env.db, row(env, mid), env.db.get_settings())


@pytest.fixture
def video(env):
    add_user(env)
    add_model(env, "clip-a", upstream="flow", provider="cluster", price_in=0, price_out=5_000 * SOM)
    add_model(env, "clip-b", upstream="flow-pro", provider="cluster", price_in=0, price_out=9_000 * SOM)
    return env


# --- the rule ------------------------------------------------------------------------------------------------------
def test_two_failed_clips_in_a_row_switch_the_video_model_off(video):
    outcome(video, "clip-a", 502, 3 * H)
    assert state(video, "clip-a") is None          # one failure says little
    outcome(video, "clip-a", 503, 60)
    st = state(video, "clip-a")
    assert st and st["streak"] == 2
    assert st["until"] == int(time.time()) - 60 + 6 * H


def test_both_flow_models_share_their_failures(video):
    """Plain and pro clips are drawn on the same browser tabs."""
    outcome(video, "clip-a", 502, 300)
    outcome(video, "clip-b", 503, 60)
    assert state(video, "clip-a") and state(video, "clip-b")


def test_a_success_breaks_the_streak(video):
    outcome(video, "clip-a", 502, 600)
    outcome(video, "clip-a", 502, 500)
    outcome(video, "clip-a", 200, 400)
    outcome(video, "clip-a", 502, 300)
    assert state(video, "clip-a") is None


def test_client_errors_and_own_refusals_do_not_count(video):
    outcome(video, "clip-a", 502, 900)
    outcome(video, "clip-a", 400, 800, error="invalid_prompt")
    outcome(video, "clip-a", 503, 700, error="model_temporarily_unavailable")
    outcome(video, "clip-a", 503, 600, error="video_interrupted")     # our own restart
    assert state(video, "clip-a") is None
    outcome(video, "clip-a", 502, 60)
    assert state(video, "clip-a")["streak"] == 2


def test_after_the_cooldown_one_trial_goes_through_and_the_pause_doubles(video):
    outcome(video, "clip-a", 502, 13 * H)
    outcome(video, "clip-a", 502, 6 * H + 60)
    assert state(video, "clip-a") is None           # 6 h passed: the next clip is a trial
    outcome(video, "clip-a", 502, 30)               # the trial failed
    st = state(video, "clip-a")
    assert st["streak"] == 3 and st["until"] == int(time.time()) - 30 + 12 * H


def test_the_pause_never_exceeds_a_day(video):
    # Switched off at 100 h ago, then every trial failed: 6 h, 12 h, 24 h, 24 h ...
    for ago in (100 * H + 1, 100 * H, 93 * H, 80 * H, 55 * H, 30 * H, 5 * H):
        outcome(video, "clip-a", 502, ago)
    st = state(video, "clip-a")
    assert st["until"] == int(time.time()) - 5 * H + 24 * H


def test_a_burst_of_retries_does_not_lengthen_the_pause(video):
    """The owner retried the same failing clip a few times within minutes: still the first pause."""
    for ago in (600, 500, 400, 300, 200, 100):
        outcome(video, "clip-a", 502, ago)
    assert state(video, "clip-a")["until"] == int(time.time()) - 500 + 6 * H


def test_old_failures_are_forgotten(video):
    outcome(video, "clip-a", 502, 20 * 86400)
    outcome(video, "clip-a", 502, 60)
    assert state(video, "clip-a") is None


def test_chat_models_need_five_failures_spread_over_a_minute(env):
    add_user(env)
    add_model(env, "chat-x")
    for ago in (40, 30, 20, 10, 5):
        outcome(env, "chat-x", 502, ago)
    assert state(env, "chat-x") is None             # one burst of parallel failures
    outcome(env, "chat-x", 502, 120)
    outcome(env, "chat-x", 502, 180)
    st = state(env, "chat-x")
    assert st and st["streak"] == 7 and st["until"] == int(time.time()) - 20 + 600


def test_exempt_models_are_never_switched_off(video):
    outcome(video, "clip-a", 502, 300)
    outcome(video, "clip-a", 502, 60)
    video.db.set_setting("auto_disable_exempt", "clip-a")
    assert state(video, "clip-a") is None
    video.db.set_setting("auto_disable_exempt", "*")
    assert state(video, "clip-b") is None


# --- signals that it works again ----------------------------------------------------------------------------------
def test_a_passing_probe_after_the_failures_switches_it_back_on(env):
    add_user(env)
    add_model(env, "omni-x", provider="omni", upstream="prov/x")
    for ago in (400, 300, 200, 100, 50):
        outcome(env, "omni-x", 502, ago)
    assert state(env, "omni-x")
    with env.db.tx() as c:
        c.execute("INSERT INTO model_probes(model, ts, ok) VALUES (?,?,0)", ("omni-x", int(time.time()) - 10))
    assert state(env, "omni-x")                     # a failed probe proves nothing
    with env.db.tx() as c:
        c.execute("INSERT INTO model_probes(model, ts, ok) VALUES (?,?,1)", ("omni-x", int(time.time()) - 5))
    assert state(env, "omni-x") is None


def test_a_browser_tab_that_becomes_usable_switches_it_back_on(video):
    outcome(video, "clip-a", 502, 5 * H)
    outcome(video, "clip-a", 502, 4 * H)
    t = int(time.time()) - 3 * H
    first = model_gate.ready_tabs([
        {"model": "flow", "browser_port": 9222, "state": "ACTIVE", "cooldown_left": 0},
        {"model": "flow", "browser_port": 9223, "state": "COOLDOWN", "cooldown_left": 0},     # failed session check
        {"model": "flow", "browser_port": 9224, "state": "COOLDOWN", "cooldown_left": 900},   # resting after an error
        {"model": "gemini", "browser_port": 9222, "state": "ACTIVE", "needs_attention": "login"},
    ])
    assert first == {"flow": {9222, 9224}, "gemini": set()}
    assert model_gate.note_workers(video.db, first, t=t) == []                 # first sighting: a baseline
    assert state(video, "clip-a")
    # A tab that drops out for one check and comes back is not a reason
    assert model_gate.note_workers(video.db, {"flow": {9222}}, t=t + 60) == []
    assert model_gate.note_workers(video.db, {"flow": {9222, 9224}}, t=t + 120) == []
    # The owner finished an account on 9223 (never usable before): counted once it stays usable
    assert model_gate.note_workers(video.db, {"flow": {9222, 9223, 9224}}, t=t + 600) == []
    assert model_gate.note_workers(video.db, {"flow": {9222, 9223, 9224}}, t=t + 1200) == []
    assert state(video, "clip-a")
    assert model_gate.note_workers(video.db, {"flow": {9222, 9223, 9224}}, t=t + 1600) == ["flow"]
    assert state(video, "clip-a") is None and state(video, "clip-b") is None
    marks = json.loads(video.db.get_settings()[model_gate.WORKERS_KEY])
    assert marks["flow"]["ports"] == [9222, 9223, 9224] and marks["flow"]["fresh"] == {}


def test_tabs_that_look_usable_only_until_their_first_check_do_not_count(video):
    """Right after the cluster program restarts every tab looks usable until the watchdog probes it."""
    outcome(video, "clip-a", 502, 5 * H)
    outcome(video, "clip-a", 502, 4 * H)
    t = int(time.time()) - 3 * H
    model_gate.note_workers(video.db, {"flow": {9222}}, t=t)
    assert model_gate.note_workers(video.db, {"flow": {9222, 9225, 9232}}, t=t + 60) == []    # restart
    assert model_gate.note_workers(video.db, {"flow": {9222}}, t=t + 400) == []               # probed: not usable
    assert model_gate.note_workers(video.db, {"flow": {9222}}, t=t + 2000) == []
    assert state(video, "clip-a")


def test_a_tab_back_after_a_long_absence_counts(video):
    outcome(video, "clip-a", 502, 6 * H)
    outcome(video, "clip-a", 502, 5 * H)
    t = int(time.time())
    model_gate.note_workers(video.db, {"flow": {9222}}, t=t - 4 * H)
    model_gate.note_workers(video.db, {"flow": set()}, t=t - 3 * H)            # account broke
    assert model_gate.note_workers(video.db, {"flow": {9222}}, t=t - 3 * H + 600) == []   # 10 min: a blip
    model_gate.note_workers(video.db, {"flow": set()}, t=t - 2 * H)
    assert model_gate.note_workers(video.db, {"flow": {9222}}, t=t - H) == []           # back after 1 h ...
    assert state(video, "clip-a")
    assert model_gate.note_workers(video.db, {"flow": {9222}}, t=t - H + 1000) == ["flow"]   # ... and it stays
    assert state(video, "clip-a") is None


def test_image_pro_follows_the_gemini_tabs(env):
    add_user(env)
    add_model(env, "pic-pro", upstream="image-pro", provider="cluster")
    outcome(env, "pic-pro", 502, 300)
    outcome(env, "pic-pro", 502, 200)
    assert state(env, "pic-pro") is None            # pictures need three
    outcome(env, "pic-pro", 502, 60)
    assert state(env, "pic-pro")["until"] == int(time.time()) - 60 + 1800
    t = int(time.time())
    model_gate.note_workers(env.db, {"gemini": set()}, t=t - 30)
    model_gate.note_workers(env.db, {"gemini": {9230}}, t=t - 20)
    assert state(env, "pic-pro")
    model_gate.note_workers(env.db, {"gemini": {9230}}, t=t - 20 + model_gate.STABLE_MIN)
    assert state(env, "pic-pro") is None


# --- what the client sees -----------------------------------------------------------------------------------------
def test_a_switched_off_video_model_is_refused_at_once_and_shown_in_the_catalog(env, cluster):  # noqa: F811
    uid = add_user(env, balance_som=100_000)
    key, _ = add_key(env, uid)
    outcome(env, "veo-1", 502, 600, uid=uid)
    outcome(env, "veo-1", 502, 60, uid=uid)
    r = env.client.post("/v1/videos", headers=bearer(key), json=BODY)
    assert r.status_code == 503, r.text
    err = r.json()["error"]
    assert err["code"] == "model_temporarily_unavailable"
    assert "temporarily unavailable" in err["message"]
    assert int(r.headers["Retry-After"]) > 3600
    assert cluster["calls"] == []                                        # nothing reached the browsers
    assert env.db.one("SELECT held FROM wallets WHERE user_id=?", (uid,))["held"] == 0
    assert env.db.scalar("SELECT COUNT(*) FROM video_jobs") == 0
    # The refusal is logged but does not lengthen the streak
    assert env.db.scalar("SELECT COUNT(*) FROM usage_logs WHERE error='model_temporarily_unavailable'") == 1
    assert model_gate.compute(env.db, row(env, "veo-1"), env.db.get_settings())["streak"] == 2

    items = {m["id"]: m for m in env.client.get("/portal/models").json()["items"]}
    assert items["veo-1"]["unavailable"] is True and items["veo-1"]["health"] == "down"
    assert items["veo-1"]["maintenance"] is False                        # the manual flag is untouched
    data = {m["id"]: m for m in env.client.get("/v1/models", headers=bearer(key)).json()["data"]}
    assert data["veo-1"]["unavailable"] is True
    assert env.db.get_settings().get("maintenance_models", "") == ""


def test_the_manual_maintenance_flag_and_the_automatic_one_are_independent(video):
    video.db.set_setting("maintenance_models", "clip-b")
    outcome(video, "clip-a", 502, 300)
    outcome(video, "clip-a", 502, 60)
    items = {m["id"]: m for m in video.client.get("/portal/models").json()["items"]}
    assert items["clip-a"]["unavailable"] is True and items["clip-a"]["maintenance"] is False
    assert items["clip-b"]["unavailable"] is True and items["clip-b"]["maintenance"] is True
    assert video.db.get_settings()["maintenance_models"] == "clip-b"


def test_a_working_model_shows_as_available(env, cluster):  # noqa: F811
    add_user(env)
    items = {m["id"]: m for m in env.client.get("/portal/models").json()["items"]}
    assert items["veo-1"]["unavailable"] is False


def test_a_switched_off_chat_model_is_refused_before_the_upstream(env):
    uid = add_user(env, balance_som=100_000)
    key, _ = add_key(env, uid)
    for ago in (300, 240, 180, 120, 60):
        outcome(env, "model-1.0", 502, ago, uid=uid)
    calls = env.up.get("calls", 0)
    r = env.client.post("/v1/chat/completions", headers=bearer(key), json=CHAT)
    assert r.status_code == 503 and r.json()["error"]["code"] == "model_temporarily_unavailable"
    assert env.up.get("calls", 0) == calls
    # The owner exempts it: the next request goes through at once
    env.db.set_setting("auto_disable_exempt", "model-1.0")
    model_gate.forget()
    assert env.client.post("/v1/chat/completions", headers=bearer(key), json=CHAT).status_code == 200


def test_real_failures_through_the_api_switch_the_video_model_off(env, cluster):  # noqa: F811
    from .test_videos import wait_done
    uid = add_user(env, balance_som=100_000)
    key, _ = add_key(env, uid)
    cluster["mode"] = "500"
    for _ in range(2):
        r = env.client.post("/v1/videos", headers=bearer(key), json=BODY)
        assert r.status_code == 200, r.text
        assert wait_done(env, r.json()["id"], key)["status"] == "failed"
        model_gate.forget()
    r = env.client.post("/v1/videos", headers=bearer(key), json=BODY)
    assert r.status_code == 503 and r.json()["error"]["code"] == "model_temporarily_unavailable"
    assert len(cluster["calls"]) == 2
