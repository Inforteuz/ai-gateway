"""In-memory rate limiters (per process)."""
from __future__ import annotations

import time
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Mapping
from threading import Lock


class SlidingWindow:
    """`limit` events per `window` seconds. allow() -> (allowed, retry_after_seconds)."""

    def __init__(self, window: float = 60.0):
        self.window = window
        self._lock = Lock()
        self._hits: dict[object, deque[float]] = defaultdict(deque)
        self._pending: Counter[object] = Counter()

    def _active_hits(self, key: object, t: float) -> deque[float] | None:
        q = self._hits.get(key)
        cutoff = t - self.window
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    def allow(self, key: object, limit: int, now: float | None = None) -> tuple[bool, int]:
        with self._lock:
            t = now if now is not None else time.monotonic()
            q = self._active_hits(key, t)
            if q and len(q) >= limit:
                return False, max(1, int(q[0] + self.window - t) + 1)
            self._hits[key].append(t)
            return True, 0

    def reserve(self, limits: Mapping[object, int]) -> tuple[bool, int]:
        """Reserve one in-flight check against each failure budget, atomically."""
        with self._lock:
            t = time.monotonic()
            retry_after = 0
            for key, limit in limits.items():
                q = self._active_hits(key, t)
                completed = len(q or ())
                if q and completed >= limit:
                    retry_after = max(retry_after, int(q[completed - limit] + self.window - t) + 1)
                elif completed + self._pending[key] >= limit:
                    retry_after = max(retry_after, 1)
            if retry_after:
                return False, retry_after
            self._pending.update(limits.keys())
            return True, 0

    def finish(self, keys: Iterable[object], *, failed: bool) -> None:
        """Release a check and count any failure before admitting another check."""
        with self._lock:
            t = time.monotonic()
            for key in keys:
                self._pending[key] -= 1
                if self._pending[key] == 0:
                    del self._pending[key]
                if failed:
                    self._hits[key].append(t)

    def hit(self, key: object, now: float | None = None) -> None:
        with self._lock:
            self._hits[key].append(now if now is not None else time.monotonic())

    def count(self, key: object, now: float | None = None) -> int:
        """Count completed events. A check awaiting captcha or a hash is still pending."""
        with self._lock:
            t = now if now is not None else time.monotonic()
            return len(self._active_hits(key, t) or ())

    def reset(self, key: object) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def prune(self) -> None:
        with self._lock:
            t = time.monotonic()
            for key in list(self._hits):
                if not self._active_hits(key, t):
                    del self._hits[key]
