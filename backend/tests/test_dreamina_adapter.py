"""The owner's second reserve (cluster/adapters/dreamina_adapter.py) against a stand-in for the site's MCP server."""
import asyncio
import base64
import json
import os
import stat
import time

import httpx
import pytest

from cluster import server
from cluster import settings as cfg
from cluster.adapters import dreamina_adapter as d

from .test_flow_video import _post
from .test_video_reserve import ASK, CLIP, LeonardoError, _clip, _flow, reserve  # noqa: F401  (fixture)

URL = "https://v16-cc.capcut.com/x/video.mp4?sig=1"


class Site:
    def __init__(self):
        self.calls, self.cost, self.sent, self.refresh = [], 50, {"status": "submitted", "quotedCredits": 50}, 200
        self.states = [{"status": "running"}, {"status": "succeeded", "resources": [
            {"downloadUrl": URL, "durationSeconds": 5.056, "width": 1280, "height": 720}]}]
        self.file, self.auth, self.sse, self.drop, self.faults = CLIP, [], False, 0, 0

    def handle(self, request):
        if request.url.path == "/oauth/token":
            self.calls.append(("refresh", dict(httpx.QueryParams(request.content.decode()))))
            return httpx.Response(self.refresh, json={"access_token": "new-a", "refresh_token": "new-r", "expires_in": 3600})
        if request.method == "GET":
            assert "authorization" not in request.headers        # the grant is never sent to the file host
            return httpx.Response(200, content=self.file)
        self.auth.append(request.headers["authorization"])
        body = json.loads(request.content)
        if "id" not in body:
            return httpx.Response(202)
        result = {}
        if body["method"] == "tools/call":
            name, a = body["params"]["name"], body["params"]["arguments"]
            if name == "get_operation_statuses" and self.drop:
                self.drop -= 1
                raise httpx.ConnectError("gone")
            if name == "get_operation_statuses" and self.faults:
                self.faults -= 1
                return httpx.Response(502)
            self.calls.append((name, a))
            answer = {"status": "ok"}
            if name == "generate_video":
                answer = {"status": "quoted", "quotedCredits": self.cost} if a.get("quoteOnly") else self.sent
            elif name == "get_operation_statuses":
                answer = {"status": "ok", "operations": [self.states.pop(0) if len(self.states) > 1 else self.states[0]]}
            result = {"content": [{"type": "text", "text": json.dumps(answer)}], "isError": answer.get("status") == "error"}
        reply = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        if self.sse:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=f"event: message\ndata: {json.dumps(reply)}\n\n")
        return httpx.Response(200, json=reply, headers={"mcp-session-id": "s1"})

    def named(self, name):
        return [a for n, a in self.calls if n == name]


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(d, "POLL", 0.0)
    return Site()


@pytest.fixture
def grant(tmp_path):
    path = tmp_path / "grant.json"
    path.write_text(json.dumps({"client_id": "c", "access_token": "old-a", "refresh_token": "old-r", "expires_at": time.time() + 3000}))
    return str(path)


def draw(site, grant, **kw):
    return asyncio.run(d.reserve_clip(grant, "a red boat", transport=httpx.MockTransport(site.handle), **kw))


@pytest.mark.parametrize("sse", [False, True])
def test_a_clip_is_quoted_then_asked_for_once(site, grant, sse):
    site.sse = sse
    data, meta = draw(site, grant, aspect="9:16")
    assert data == CLIP and meta == {"seconds": 5.056, "size": "1280x720", "fps": 24}
    quote, ask = site.named("generate_video")
    assert quote["quoteOnly"] is True and "quoteOnly" not in ask
    assert quote["clientRequestId"] != ask["clientRequestId"]
    assert (ask["prompt"], ask["ratio"], ask["mode"], ask["durationSeconds"]) == ("a red boat", "9:16", "t2v", 5)
    assert site.named("get_operation_statuses")[0]["clientRequestIds"] == [ask["clientRequestId"]]
    assert set(site.auth) == {"Bearer old-a"} and not site.named("refresh")


@pytest.mark.parametrize("cost", [d.MAX_COST + 1, None])
def test_a_dearer_clip_is_not_bought(site, grant, cost):
    site.cost = cost
    with pytest.raises(d.DreaminaError) as e:
        draw(site, grant)
    assert e.value.code == "unavailable" and len(site.named("generate_video")) == 1


def test_a_price_that_needs_the_owners_yes_is_left_alone(site, grant):
    site.sent = {"status": "confirmation_required", "planId": "p", "quotedCredits": 50}
    with pytest.raises(d.DreaminaError) as e:
        draw(site, grant)
    assert e.value.code == "unavailable" and len(site.named("generate_video")) == 2


@pytest.mark.parametrize("text, code", [("Insufficient credits for this request", "quota_exceeded"),
                                        ("Input violates the content policy", "content_refused"),
                                        ("The selected model requires VIP membership", "unavailable")])
def test_failures_are_told_apart(site, grant, text, code):
    site.sent = {"status": "error", "message": text}
    with pytest.raises(d.DreaminaError) as e:
        draw(site, grant)
    assert e.value.code == code
    site.sent, site.states = {"status": "submitted"}, [{"status": "failed", "message": text}]
    with pytest.raises(d.DreaminaError) as e:
        draw(site, grant)
    assert e.value.code == code


def test_a_lost_connection_after_the_order_does_not_order_again(site, grant):
    site.drop, site.faults = 3, 2
    assert draw(site, grant)[0] == CLIP
    assert len(site.named("generate_video")) == 2


def test_time_runs_out(site, grant):
    site.states = [{"status": "running"}]
    with pytest.raises(d.DreaminaError) as e:
        draw(site, grant, timeout=0.2)
    assert e.value.code == "timeout"


def test_an_old_grant_is_renewed_and_kept(site, grant):
    old = json.load(open(grant))
    json.dump({**old, "expires_at": time.time() + 60}, open(grant, "w"))
    draw(site, grant)
    kept = json.load(open(grant))
    assert site.named("refresh")[0]["refresh_token"] == "old-r"
    assert (kept["access_token"], kept["refresh_token"], kept["client_id"]) == ("new-a", "new-r", "c")
    assert kept["expires_at"] > time.time() + 3000 and stat.S_IMODE(os.stat(grant).st_mode) == 0o600
    assert set(site.auth) == {"Bearer new-a"}


def test_a_withdrawn_grant_asks_for_a_new_login(site, grant, tmp_path):
    json.dump({**json.load(open(grant)), "expires_at": 0}, open(grant, "w"))
    site.refresh = 400
    with pytest.raises(d.DreaminaError) as e:
        draw(site, grant)
    assert e.value.code == "login_required" and "old-r" not in str(e.value)
    assert json.load(open(grant))["refresh_token"] == "old-r"
    (tmp_path / "bad.json").write_text("{")
    with pytest.raises(d.DreaminaError) as e:
        draw(site, str(tmp_path / "bad.json"))
    assert e.value.code == "login_required"


@pytest.mark.parametrize("url", ["https://capcut.com.evil.test/v.mp4", "http://v16-cc.capcut.com/v.mp4", "https://127.0.0.1/v.mp4"])
def test_the_clip_comes_only_from_the_site(site, grant, url):
    site.states[-1]["resources"][0]["downloadUrl"] = url
    with pytest.raises(d.DreaminaError) as e:
        draw(site, grant)
    assert e.value.code == "unavailable"


# --- its place behind the first reserve -----------------------------------------------------------

@pytest.fixture
def second(monkeypatch, grant):
    calls = []

    async def fake(path, prompt, aspect="16:9"):
        calls.append((prompt, aspect))
        if second_error:
            raise second_error[0]
        return CLIP + b"2", {"seconds": 5, "size": "1280x720"}

    second_error = []
    monkeypatch.setattr(d, "reserve_clip", fake)
    monkeypatch.setattr(server, "_dreamina_rest_until", 0.0)
    calls_view = type("S", (), {"calls": calls, "error": second_error})
    return calls_view


@pytest.fixture
def both(reserve, second, monkeypatch, grant):  # noqa: F811
    monkeypatch.setattr(cfg, "DREAMINA_FILE", grant)
    return reserve, second


def test_it_draws_when_the_first_reserve_has_no_credits(both):
    first, second = both
    first.error = LeonardoError("quota_exceeded", "x")
    r = _post([_flow()], {**ASK, "size": "720x1280"})
    assert _clip(r) == CLIP + b"2" and second.calls == [("a red boat", "9:16")]
    assert "dreamina" not in r.text.lower()
    assert _clip(_post([_flow()], ASK)) == CLIP + b"2" and len(first.calls) == 1      # the first one rests


def test_the_first_reserve_goes_first_and_is_not_needed(both, monkeypatch):
    first, second = both
    assert _clip(_post([_flow()], ASK)) == CLIP and second.calls == []
    monkeypatch.setattr(cfg, "LEONARDO_PORT", 0)
    assert _clip(_post([_flow()], ASK)) == CLIP + b"2"


@pytest.mark.parametrize("code", ["content_refused", "timeout"])
def test_not_after_a_refusal_or_a_spent_wait(both, code):
    first, second = both
    first.error = LeonardoError(code, "x")
    assert _post([_flow()], ASK).status_code == 503 and second.calls == []


def test_not_for_pictures_nor_for_others(both):
    first, second = both
    first.error = LeonardoError("quota_exceeded", "x")
    image = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
    assert _post([_flow()], {**ASK, "image": image}).status_code == 503
    assert _post([_flow()], {"prompt": "x"}).status_code == 503
    assert second.calls == []


def test_it_rests_without_credits(both):
    first, second = both
    first.error = LeonardoError("quota_exceeded", "x")
    second.error.append(d.DreaminaError("quota_exceeded", "x"))
    for _ in range(2):
        assert _post([_flow()], ASK).status_code == 503
    assert len(second.calls) == 1
    assert abs(server._dreamina_rest_until - server._next_utc_midnight()) < 30
