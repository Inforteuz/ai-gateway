"""IP -> place for the admin usage log, looked up offline (2026-12-06)."""
import gzip
import os
import time

import httpx

from app import geoip

from .conftest import add_key, add_user


class _Reader:
    def __init__(self, records):
        self.records = records

    def get(self, ip):
        return self.records.get(ip)

    def close(self):
        pass


def _with_reader(monkeypatch, records):
    geoip._place.cache_clear()
    monkeypatch.setattr(geoip, "_open", lambda: (_Reader(records), 1.0))


def test_a_public_ip_reads_as_country_region_and_city(monkeypatch):
    _with_reader(monkeypatch, {
        "5.133.122.216": {"country": {"iso_code": "UZ"}, "subdivisions": [{"names": {"en": "Tashkent"}}],
                          "city": {"names": {"en": "Tashkent"}}},
        "84.54.70.1": {"country": {"iso_code": "UZ"}, "subdivisions": [{"names": {"en": "Samarqand Region"}}],
                       "city": {"names": {"en": "Samarkand"}}}})
    assert geoip.lookup("5.133.122.216") == "UZ, Tashkent"          # the same name once
    assert geoip.lookup("84.54.70.1") == "UZ, Samarkand, Samarqand Region"


def test_private_unknown_and_bad_ips(monkeypatch):
    _with_reader(monkeypatch, {})
    assert geoip.lookup("172.30.240.3") == "local network"
    assert geoip.lookup("8.8.8.8") == ""
    assert geoip.lookup("not-an-ip") == "" and geoip.lookup(None) == ""


def test_without_a_database_nothing_is_looked_up(monkeypatch, tmp_path):
    geoip._place.cache_clear()
    monkeypatch.setattr(geoip, "DIR", str(tmp_path))
    monkeypatch.setattr(geoip, "_reader", None)
    assert geoip.lookup("8.8.8.8") == ""


def test_a_fresh_database_is_not_downloaded_again(monkeypatch, tmp_path):
    monkeypatch.setattr(geoip, "DIR", str(tmp_path))
    (tmp_path / geoip.FILE).write_bytes(b"old")

    def boom(request):
        raise AssertionError("no download while the file is fresh")
    assert geoip.refresh(client=httpx.Client(transport=httpx.MockTransport(boom))) is False


def test_a_download_that_cannot_be_read_never_replaces_the_database(monkeypatch, tmp_path):
    monkeypatch.setattr(geoip, "DIR", str(tmp_path))
    old = tmp_path / geoip.FILE
    old.write_bytes(b"old")
    stale = time.time() - geoip.REFRESH_AFTER - 10
    os.utime(old, (stale, stale))
    seen = []

    def serve(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=gzip.compress(b"not a database"))
    assert geoip.refresh(client=httpx.Client(transport=httpx.MockTransport(serve))) is False
    assert old.read_bytes() == b"old"
    assert len(seen) == 2 and "dbip-city-lite-" in seen[0]            # this month, then last month
    assert sorted(p.name for p in tmp_path.iterdir()) == [geoip.FILE]  # no leftovers


def test_the_admin_usage_log_shows_the_ip_and_its_place(env, monkeypatch):
    from app import billing
    from .test_instances_admin import as_admin
    _with_reader(monkeypatch, {"5.133.122.216": {"country": {"iso_code": "UZ"}, "city": {"names": {"en": "Tashkent"}}}})
    uid = add_user(env, "ipuser@test.uz")
    _, key_id = add_key(env, uid)
    billing.log_rejection(env.db, request_id="req_ip1", user_id=uid, key_id=key_id, model="m",
                          endpoint="chat/completions", status_code=429, code="rate_limited", stream=False,
                          ip="5.133.122.216")
    as_admin(env)
    item = env.client.get("/portal/admin/usage").json()["items"][0]
    assert item["ip"] == "5.133.122.216" and item["ip_place"] == "UZ, Tashkent"
    assert env.client.get("/portal/admin/usage", params={"q": "5.133.122"}).json()["total"] == 1
