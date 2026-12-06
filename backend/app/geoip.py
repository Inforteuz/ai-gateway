"""Where a request came from, for the admin usage log (owner's call 2026-12-06).

The DB-IP Lite city database (CC BY 4.0, https://db-ip.com) is kept in SF_GEOIP_DIR (a volume of its
own) and refreshed about once a month by `loop`. Lookups are local: an IP never leaves the server.
Without the database every lookup is "" and the admin page shows the bare IP.
"""
from __future__ import annotations

import asyncio
import datetime
import functools
import gzip
import ipaddress
import logging
import os
import shutil
import threading
import time

import httpx

log = logging.getLogger("geoip")

DIR = os.getenv("SF_GEOIP_DIR", "/app/geoip")
FILE = "dbip-city-lite.mmdb"
URL = "https://download.db-ip.com/free/dbip-city-lite-{month}.mmdb.gz"
REFRESH_AFTER = 32 * 86400         # the database is published monthly
CHECK_EVERY = 86400
FIRST_CHECK_DELAY = 90

_lock = threading.Lock()
_reader = None
_mtime = 0.0


def path() -> str:
    return os.path.join(DIR, FILE)


def _open():
    """The reader for the database on disk, reopened when a refresh replaced the file."""
    global _reader, _mtime
    try:
        mtime = os.path.getmtime(path())
    except OSError:
        return None, 0.0
    if _reader is None or mtime != _mtime:
        with _lock:
            if _reader is None or mtime != _mtime:
                try:
                    import maxminddb
                    reader = maxminddb.open_database(path())
                except Exception as e:  # a broken or half-written file: keep the old reader
                    log.warning("geoip database could not be opened: %s", type(e).__name__)
                    return _reader, _mtime
                old, _reader, _mtime = _reader, reader, mtime
                if old is not None:
                    old.close()
    return _reader, _mtime


def _name(node) -> str:
    names = (node or {}).get("names") or {}
    return str(names.get("en") or next(iter(names.values()), "") or "")


@functools.lru_cache(maxsize=8192)
def _place(ip: str, _version: float) -> str:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ""
    if addr.is_private or addr.is_loopback or addr.is_link_local:
        return "local network"
    reader, _ = _open()
    if reader is None:
        return ""
    try:
        rec = reader.get(ip) or {}
    except Exception:
        return ""
    country = (rec.get("country") or {}).get("iso_code") or ""
    region = _name((rec.get("subdivisions") or [None])[0])
    city = _name(rec.get("city"))
    parts = [p for p in (city, region) if p]
    parts = list(dict.fromkeys(parts))           # "Tashkent, Tashkent" -> "Tashkent"
    return ", ".join(([country] if country else []) + parts)


def lookup(ip: str | None) -> str:
    """"UZ, Tashkent" style place of an IP; "" when unknown or without the database."""
    if not ip:
        return ""
    _, version = _open()
    return _place(str(ip).strip(), version)


def _stale(now: float) -> bool:
    try:
        return now - os.path.getmtime(path()) > REFRESH_AFTER
    except OSError:
        return True


def refresh(now: float | None = None, client: httpx.Client | None = None) -> bool:
    """Downloads this month's database (last month's if it is not out yet) when ours is old.
    Returns True when a new file was put in place."""
    now = now or time.time()
    if not os.path.isdir(DIR) or not os.access(DIR, os.W_OK) or not _stale(now):
        return False
    day = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date()
    first = day.replace(day=1)
    months = [first.strftime("%Y-%m"), (first - datetime.timedelta(days=1)).strftime("%Y-%m")]
    gz, tmp = path() + ".gz.part", path() + ".part"
    own = client is None
    client = client or httpx.Client(timeout=120, follow_redirects=True)
    try:
        for month in months:
            try:
                with client.stream("GET", URL.format(month=month)) as r:
                    if r.status_code != 200:
                        continue
                    with open(gz, "wb") as f:
                        for chunk in r.iter_bytes(1 << 20):
                            f.write(chunk)
                with gzip.open(gz, "rb") as src, open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                import maxminddb
                maxminddb.open_database(tmp).close()      # a file that cannot be read never replaces ours
                os.replace(tmp, path())
                log.info("geoip database updated: %s", month)
                return True
            except Exception as e:
                log.warning("geoip download %s failed: %s", month, type(e).__name__)
        return False
    finally:
        for p in (gz, tmp):
            try:
                os.remove(p)
            except OSError:
                pass
        if own:
            client.close()


async def loop(app) -> None:
    from fastapi.concurrency import run_in_threadpool
    await asyncio.sleep(FIRST_CHECK_DELAY)
    while True:
        try:
            await run_in_threadpool(refresh)
        except Exception as e:
            log.warning("geoip refresh failed: %s", type(e).__name__)
        await asyncio.sleep(CHECK_EVERY)
