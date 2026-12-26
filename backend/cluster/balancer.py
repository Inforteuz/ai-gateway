"""Load distribution and failover across workers.

v2 improvements:
  - Circuit breaker: no requests are sent to a model that is completely down
  - Bounded wait queue: if a busy worker may free up soon, wait briefly
  - Health score: more reliable workers are picked first
  - Metrics: the outcome and latency of every request are recorded
"""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from typing import Iterable, List, Optional, Sequence, Tuple

from . import logs, metrics, runmeta
from . import self_heal
from . import settings as cfg
from .circuit import CircuitRegistry
from .pool import ClusterPool, ImageRefused, WorkerTab

log = logs.get("balancer")


# How long to wait for a busy worker's lock to be released.
# If another FREE candidate exists, a busy worker is waited on this long (then we move to the free one).
# If the only candidate is busy, we queue for up to `cfg.QUEUE_WAIT_SECONDS`.
WAIT_FOR_LOCK_SECONDS = 2.0



class DispatchError(RuntimeError):
    """Balancer failure. `status` and `code` set the HTTP status returned to the client.

    Distinct subclasses keep "model does not support this feature", "queue
    full" and "provider did not answer" distinguishable for the client instead
    of collapsing them all into one generic 503/502.
    """
    status = 503
    code = "model_unavailable"
    retry_after: Optional[int] = 15


class Unsupported(DispatchError):
    """The model does not support the requested feature at all (image, file, tools...)."""
    status, code, retry_after = 400, "unsupported_feature", None


class NoWorker(DispatchError):
    """The model has no running instance (all inactive)."""
    status, code, retry_after = 503, "model_unavailable", 30


class QueueFull(DispatchError):
    """Too many requests waiting in the queue; the request is rejected immediately."""
    status, code, retry_after = 503, "queue_full", 10


class Busy(DispatchError):
    """Queue wait timed out; the worker did not free up."""
    status, code, retry_after = 503, "model_busy", 15


class Refused(DispatchError):
    """The provider refused the request itself (an image it will not draw or edit)."""
    status, code, retry_after = 400, "image_refused", None


REFUSED_MESSAGE = "The model refused this image request. Change the request or the picture."


class UpstreamFailed(DispatchError):
    """The worker took the request but could not answer (timeout, disconnect, empty answer)."""
    status, code, retry_after = 502, "upstream_failed", 10


def _circuit_key(worker: WorkerTab) -> str:
    # A broken account must never open the circuit of healthy sibling accounts.
    return f"{worker.model_name}:{worker.browser_port}"


def _dispatch_lock(worker: WorkerTab):
    return getattr(worker, "dispatch_lock", worker.lock)


def _release_claim(worker: WorkerTab) -> None:
    release = getattr(worker, "release_claim", None)
    if release is not None:
        release()


def _is_busy(worker: WorkerTab) -> bool:
    """The lock is held OR has waiters.

    `locked()` returns False right after release, before the next waiter has
    woken up. An `acquire()` at that moment joins the end of the FIFO queue
    and waits indefinitely, so waiters are counted too.
    """
    lock = _dispatch_lock(worker)
    # A parallel-tab sibling that may not join its account yet counts as busy
    blocked = getattr(worker, "sibling_blocked", None)
    if blocked is not None and blocked():
        return True
    return (lock.locked() or bool(getattr(lock, "_waiters", None))
            or worker.lock.locked() or bool(getattr(worker.lock, "_waiters", None)))


def _stream_committed() -> bool:
    """True once live streaming has sent part of this request's answer to the client."""
    return bool(runmeta.get().get("stream_committed"))


class ClusterBalancer:
    def __init__(self, pool: ClusterPool):
        self.pool = pool
        # Circuit breaker: open after 5 consecutive failures, half-open after 60s
        self.circuits = CircuitRegistry(failure_threshold=5, recovery_timeout=60.0)
        self.metrics = metrics.get()
        # Requests waiting in each model's queue (for the QueueFull limit)
        self._waiting: dict[str, int] = {}
        # The same requests in arrival order: each entry lists the tabs that request could take now
        self._waiting_line: dict[str, list] = {}

    def pick_candidates(self, requested_model: Optional[str] = "auto",
                        require: Sequence[str] = ()) -> List[WorkerTab]:
        """Matching workers, best first (free, healthy, least used).

        `require` lists the required capabilities ("vision", "files", "image_gen").
        Workers lacking one are excluded entirely: a request with an image cannot
        go to a text-only worker, otherwise the model would answer without seeing
        the image and the user would not even know.
        """
        model_req = (requested_model or "auto").lower()

        if model_req in cfg.DEFAULT_PRIORITY_ORDER:
            # A specific model was requested: send only to that model's workers.
            # No failover to ANOTHER model (the user knows exactly what they asked for).
            target = self.pool.workers_for_model(model_req)
            others = []
        elif model_req in cfg.DEEPSEEK_MODEL_ALIASES:
            target = self.pool.workers_for_model("deepseek")
            others = []
        else:
            # "auto" or unknown model: all workers allowed (failover inside)
            target = list(self.pool.workers)
            others = []

        # Circuit breaker check: skip models whose circuit is open
        target = [w for w in target if self.circuits.get(_circuit_key(w)).is_available()]
        # Media-only tabs (Flow) never take chat or image work, even under "auto"
        target = [w for w in target if getattr(getattr(w.adapter, "caps", None), "chat", True)]

        # Capability filter (vision / files / image_gen)
        if require:
            target = [w for w in target
                      if all(getattr(w.adapter.caps, c, False) for c in require)]

        # Sort by health score + request count
        def _key(w: WorkerTab) -> tuple:
            # A tab holding a ready clean chat first: it saves the whole new-chat
            # wait. Then healthiest, least used, oldest.
            warm = 0 if getattr(w, 'warm_since', 0.0) else 1
            return (warm, -w.health_score, w.total_requests, w.last_used)

        available = [w for w in target if w.is_available() and not _is_busy(w)]
        available.sort(key=_key)
        # A worker with a failed session probe is unhealthy, not merely busy.
        # Keep it out of the fallback queue as well; otherwise the second list
        # below silently reintroduced the exact timeout-prone tab that
        # WorkerTab.is_available() had filtered out.
        busy_but_fresh = [w for w in target
                          if w not in available
                          and time.time() >= w.cooldown_until
                          and not (isinstance(getattr(w, "last_probe", None), dict)
                                   and w.last_probe.get("ok") is False)]
        busy_but_fresh.sort(key=_key)
        backup = [w for w in others if w.is_available()]
        backup.sort(key=_key)

        if model_req == "auto":
            # Image work has a separate latency profile. Prefer the fastest
            # image-capable providers while retaining the normal health/warm
            # tie-breakers inside each provider.
            order = (cfg.IMAGE_PRIORITY_ORDER if "image_gen" in require
                     else cfg.DEFAULT_PRIORITY_ORDER)
            priority = {m: i for i, m in enumerate(order)}
            available.sort(key=lambda w: (priority.get(w.model_name, 999), *_key(w)))

        if "image_gen" in require:
            # Prefer regular accounts among ready tabs. An idle parked account
            # can still answer immediately when the regular ones are busy or down.
            now = time.time()
            parked = {_circuit_key(w) for w in target if getattr(w, "image_parked_until", 0.0) > now}
            available.sort(key=lambda w: _circuit_key(w) in parked)
            busy_but_fresh.sort(key=lambda w: _circuit_key(w) in parked)

        return available + busy_but_fresh + backup

    def _account_tabs(self, worker: WorkerTab) -> list[WorkerTab]:
        return [w for w in self.pool.workers_for_model(worker.model_name) if w.browser_port == worker.browser_port]

    def _note_drawn(self, worker: WorkerTab, refused_by: Iterable[WorkerTab]) -> None:
        """A picture came back: the accounts that refused this same request refused it
        for themselves. Count that against them and park one that keeps doing it.
        Only accounts of the same provider: another provider drawing it says nothing about the account."""
        for sibling in self._account_tabs(worker):
            sibling.image_refusals = 0
        for w in refused_by:
            if w.model_name != worker.model_name:
                continue
            siblings = self._account_tabs(w) or [w]
            refusals = max(getattr(tab, "image_refusals", 0) for tab in siblings) + 1
            if refusals >= max(1, cfg.IMAGE_PARK_AFTER):
                parked_until = time.time() + cfg.IMAGE_PARK_SECONDS
                for tab in siblings:
                    tab.image_parked_until = parked_until
                refusals = 0
                log.warning("%s (port %d) refuses pictures other accounts draw: out of image work for %ds",
                            w.model_name, w.browser_port, cfg.IMAGE_PARK_SECONDS)
            for tab in siblings:
                tab.image_refusals = refusals

    async def _wait_for_lock(self, worker: WorkerTab, max_wait: float) -> bool:
        """Wait up to `max_wait` seconds for a busy worker's lock. True if it was released."""
        if not worker.lock.locked():
            return True
        start = time.monotonic()
        while worker.lock.locked() and (time.monotonic() - start) < max_wait:
            await asyncio.sleep(0.1)
        return not worker.lock.locked()

    def _soonest_cooldown(self, candidates: List[WorkerTab]) -> Optional[float]:
        """Seconds until the earliest cooling-down worker becomes available."""
        now = time.time()
        waits = [w.cooldown_until - now for w in candidates if w.cooldown_until > now]
        return min(waits) if waits else None

    async def execute(
        self,
        prompt_text: str,
        requested_model: str = "auto",
        timeout_per_worker: int = 40,
        require: Sequence[str] = (),
        attachment_paths: Optional[List[str]] = None,
        images_only: bool = False,
        want_images: bool = False,
        spill_to: Optional[str] = None,
    ) -> Tuple[str, str, WorkerTab, List[Tuple[str, str]]]:
        """Send the request to a matching worker.

        `spill_to`: a model that takes the request AT ONCE when every tab of the
        requested model is busy, instead of the request waiting in the queue.
        Returns (answer, model used, worker, images).
        """
        await self.pool.scan(force=False)
        # The capability check is SEPARATE from availability, so a temporarily
        # inactive model is not reported as "unsupported" (or vice versa). Only
        # the adapter's declared capabilities are considered here.
        missing = self.missing_caps(requested_model, require)
        if missing:
            nice = {"vision": "rasmni ko'rish", "files": "fayl o'qish",
                    "image_gen": "rasm yaratish", "image_edit": "rasm tahrirlash", "tool_calling": "vosita chaqirish (tools)"}
            need = ", ".join(nice.get(c, c) for c in missing)
            # NOTE: provider names must not appear in the error text.
            raise Unsupported(
                f"Tanlangan model bu imkoniyatni qo'llab-quvvatlamaydi: {need}. "
                f"Modellar ro'yxatidan imkoniyati bor modelni tanlang.")
        if not self.pick_candidates(requested_model, require):
            # Matching workers exist but are all in a SHORT cooldown (e.g. 15 s after
            # one empty answer). `pick_candidates` skips cooling-down workers, so
            # without this wait a single empty answer would fail the next several
            # requests with an immediate 503.
            wait = self._soonest_cooldown(self._matching(requested_model, require))
            if wait is not None and wait <= cfg.MAX_COOLDOWN_WAIT:
                log.info("matching worker cooling down, waiting %.1fs (model=%s)", wait, requested_model)
                await asyncio.sleep(wait + 0.2)
            if not self.pick_candidates(requested_model, require):
                raise NoWorker("The model is unavailable right now. Try again shortly.")
        return await self._dispatch(prompt_text, requested_model, timeout_per_worker,
                                    time.monotonic(), retried=False, require=require,
                                    attachment_paths=attachment_paths,
                                    images_only=images_only, want_images=want_images,
                                    spill_to=spill_to)

    def _matching(self, requested_model: Optional[str], require: Sequence[str]) -> List[WorkerTab]:
        """Workers matching model and capabilities, REGARDLESS of busy/cooldown state."""
        model_req = (requested_model or "auto").lower()
        if model_req in cfg.DEEPSEEK_MODEL_ALIASES:
            ws = self.pool.workers_for_model("deepseek")
        elif model_req in cfg.DEFAULT_PRIORITY_ORDER:
            ws = self.pool.workers_for_model(model_req)
        else:
            ws = list(self.pool.workers)
        ws = [w for w in ws if getattr(getattr(w.adapter, "caps", None), "chat", True)]
        return [w for w in ws if self.circuits.get(_circuit_key(w)).is_available()
                and all(getattr(w.adapter.caps, c, False) for c in require)]

    def missing_caps(self, requested_model: Optional[str], require: Sequence[str]) -> list[str]:
        """Capabilities that NO instance of the model has (regardless of availability)."""
        if not require:
            return []
        model_req = (requested_model or "auto").lower()
        if model_req in cfg.DEEPSEEK_MODEL_ALIASES:
            workers = self.pool.workers_for_model("deepseek")
        elif model_req in cfg.DEFAULT_PRIORITY_ORDER:
            workers = self.pool.workers_for_model(model_req)
        else:
            workers = list(self.pool.workers)
        if not workers:
            return []   # no instance: that is "unavailable", not "unsupported"
        return [c for c in require
                if not any(getattr(w.adapter.caps, c, False) for w in workers)]

    @asynccontextmanager
    async def _queue_slot(self, model: str):
        """A slot in the model's queue. Raises QueueFull immediately when over the limit."""
        n = self._waiting.get(model, 0)
        if n >= cfg.QUEUE_MAX_WAITING:
            raise QueueFull(
                "The queue is full — too many requests for this model right now. "
                "Try again shortly.")
        self._waiting[model] = n + 1
        try:
            yield
        finally:
            self._waiting[model] = max(0, self._waiting.get(model, 1) - 1)

    @staticmethod
    def _stop_prewarm(workers: Sequence[WorkerTab]) -> None:
        """Cancel the clean-chat preparation of these tabs so a waiting request gets them at once.

        MEASURED 2026-12-04 (72 h): Gemini dispatch waited 75 s at p95 while prewarm ran on 5 of 8
        answers; a queued request found the tab locked by the preparation for the next request."""
        for w in workers:
            task = getattr(w, "prewarm_task", None)
            if task is not None and not task.done():
                task.cancel()
                runmeta.get()["prewarm_stopped"] = runmeta.get().get("prewarm_stopped", 0) + 1
                log.info("prewarm stopped for a waiting request model=%s port=%d", w.model_name, w.browser_port)

    def _remaining(self, t0: float) -> float:
        """Seconds left of the overall request deadline."""
        return cfg.REQUEST_DEADLINE - (time.monotonic() - t0)


    async def _wait_for_recovery(self, requested_model: str,
                                 require: Sequence[str],
                                 failed_ports: Optional[set] = None,
                                 deadline: Optional[float] = None) -> bool:
        """Recover a crashed instance and prepare the request for a retry.

        If the browser drops mid-request, waiting for the watchdog's next cycle
        would be far too slow (45s x 3). So the failed port is checked right
        away and, if needed, recovered right here.
        """
        loop = asyncio.get_event_loop()

        # 1) Try to recover the port that failed during the request right away
        for port in sorted(failed_ports or ()):
            try:
                recovered = await asyncio.wait_for(loop.run_in_executor(None, self_heal.fast_recover, port),
                                               timeout=max(0.001, min(cfg.HEAL_WAIT_SECONDS,
                                                   deadline - time.monotonic() if deadline else cfg.HEAL_WAIT_SECONDS)))
            except asyncio.TimeoutError:
                return False
            if recovered:
                try:
                    await self.pool.scan(force=True)
                except Exception:
                    pass
                if self.pick_candidates(requested_model, require):
                    return True

        # 2) If the watchdog is recovering another instance, wait for it
        if not any(self_heal.is_recovering(p) for p in cfg.CDP_PORTS):
            return False

        until = time.monotonic() + cfg.HEAL_WAIT_SECONDS
        if deadline is not None:
            # Do not exceed the overall request deadline
            until = min(until, deadline)
        log.info("instance recovering, holding request for up to %ds",
                 cfg.HEAL_WAIT_SECONDS)
        while time.monotonic() < until:
            await asyncio.sleep(5)
            if not any(self_heal.is_recovering(p) for p in cfg.CDP_PORTS):
                # Recovery finished: rescan so the worker list is refreshed
                try:
                    await self.pool.scan(force=True)
                except Exception:
                    pass
                return bool(self.pick_candidates(requested_model, require))
        return False

    async def _dispatch(
        self,
        prompt_text: str,
        requested_model: str,
        timeout_per_worker: int,
        t0: float,
        retried: bool,
        healed: bool = False,
        require: Sequence[str] = (),
        attachment_paths: Optional[List[str]] = None,
        images_only: bool = False,
        want_images: bool = False,
        spill_to: Optional[str] = None,
        refused_by: Optional[dict[int, WorkerTab]] = None,
    ) -> Tuple[str, str, WorkerTab, List[Tuple[str, str]]]:
        candidates = self.pick_candidates(requested_model, require)

        # If every matching worker is in a short cooldown, do not return 503 right away;
        # wait for one to free up. Otherwise a single transient fault also fails the next
        # few requests and the user thinks the model is gone entirely.
        if candidates and not any(w.is_available() for w in candidates):
            wait = self._soonest_cooldown(candidates)
            if wait is not None and wait <= cfg.MAX_COOLDOWN_WAIT:
                log.info("all workers cooling down, waiting %.1fs (model=%s)", wait, requested_model)
                await asyncio.sleep(wait + 0.2)
                candidates = self.pick_candidates(requested_model, require)

        last_error = ""
        tried = 0
        failed_ports: set[int] = set()
        gemini_timed_out = False
        broke = 0           # attempts that failed for a technical reason (timeout, error, empty answer)
        if refused_by is None:
            refused_by = {}

        ruled = False       # a provider said that its rules forbid this picture
        waited_busy = False
        # One bounded queue slot per request, and reselect across ALL accounts on
        # every wakeup. Waiting on one tab's FIFO can strand idle sibling accounts.
        queue_deadline = time.monotonic() + min(cfg.QUEUE_WAIT_SECONDS, max(0, self._remaining(t0) - 1))
        attempted = set()

        picture = bool(want_images or images_only)

        def untried(model):
            now = time.time()
            left = [w for w in self.pick_candidates(model, require)
                    if id(w) not in attempted and w.browser_port not in refused_by and now >= w.cooldown_until]
            if refused_by:
                # 2026-12-26: under "auto" both tries went to Gemini accounts, which gave the same text answer
                # to the same photo (7 of 9 second tries in a day), and ChatGPT was never asked. The second
                # opinion comes from another provider when one can take the request; see `ruled` below for how many tries there are.
                said_no = {w.model_name for w in refused_by.values()}
                left.sort(key=lambda w: w.model_name in said_no)
            return left

        def picture_failed(worker) -> None:
            """A picture timed out or came back empty: an account that keeps doing it is parked
            (picked last for pictures, as one that refuses them) for IMAGE_STUCK_COOLDOWN."""
            if not picture:
                return
            siblings = self._account_tabs(worker) or [worker]
            streak = max(getattr(tab, "image_fail_streak", 0) for tab in siblings) + 1
            if streak >= max(1, cfg.IMAGE_FAIL_STREAK):
                parked_until = time.time() + cfg.IMAGE_STUCK_COOLDOWN
                for tab in siblings:
                    tab.image_parked_until = max(getattr(tab, "image_parked_until", 0.0), parked_until)
                streak = 0
                log.warning("%s (port %d) failed %d pictures in a row: picked last for pictures for %ds",
                            worker.model_name, worker.browser_port, max(1, cfg.IMAGE_FAIL_STREAK),
                            cfg.IMAGE_STUCK_COOLDOWN)
            for tab in siblings:
                tab.image_fail_streak = streak

        while self._remaining(t0) > 0:
            if _stream_committed():
                break
            candidates = untried(requested_model)
            worker = next((w for w in candidates if not _is_busy(w)), None)
            failed_enough = (cfg.SPILL_AFTER_FAILURES > 0 and
                             (len(failed_ports) >= cfg.SPILL_AFTER_FAILURES or gemini_timed_out))
            if spill_to and (worker is None or failed_enough):
                # Every tab of the requested model is busy (or must keep its account's
                # send gap): a free tab of the spill model answers now instead of the
                # request queueing. Measured 2026-10-25: deepseek answered an 85k-char
                # agent prompt (sent as context.txt) with a correct tool call in 5.6 s,
                # while queued qwen requests waited up to 45 s and then took 10-110 s.
                free = [w for w in untried(spill_to) if not _is_busy(w)]
                if free:
                    log.info("%s unavailable (%d failed accounts, busy=%s), answering on %s",
                             requested_model, len(failed_ports), worker is None, spill_to)
                    result = await self._dispatch(
                        prompt_text, spill_to, timeout_per_worker, t0, retried=retried,
                        require=require, attachment_paths=attachment_paths,
                        images_only=images_only, want_images=want_images, refused_by=refused_by)
                    # The worker sets its provider-variant flag while running;
                    # set cross-provider fallback after it returns.
                    runmeta.get()["fallback"] = True
                    return result
            if not candidates:
                break
            if picture and tried and self._remaining(t0) < cfg.IMAGE_MIN_ATTEMPT_SECONDS:
                break       # too little time left for another picture: it could only time out
            if worker is None:
                waited_busy = True
                async with self._queue_slot(requested_model):
                    # A tab busy only preparing a clean chat for "the next request" is held for
                    # this one: stop the preparation, the request checks the page itself.
                    self._stop_prewarm(candidates)

                    def ready() -> list:
                        return [w for w in untried(requested_model) if not _is_busy(w)]

                    # Oldest first: every waiter polls on its own, so on a loaded machine a later
                    # request could take the tab before an earlier one (seen 2026-12-24). A tab is
                    # left to an earlier waiter only when that one can use it.
                    line = self._waiting_line.setdefault(requested_model, [])
                    line.append(ready)
                    try:
                        while time.monotonic() < queue_deadline:
                            await asyncio.sleep(min(0.05, max(0, queue_deadline - time.monotonic())))
                            mine = ready()
                            if mine:
                                theirs = {id(w) for earlier in line[:line.index(ready)] for w in earlier()}
                                worker = next((w for w in mine if id(w) not in theirs), None)
                                if worker is not None:
                                    break
                    finally:
                        line.remove(ready)
                if worker is None:
                    break
            # Same step as the pick, no await in between: see WorkerTab.claim
            claim = getattr(worker, "claim", None)
            if claim is not None:
                claim()
            dispatch_lock = _dispatch_lock(worker)
            try:
                await dispatch_lock.acquire()
            except BaseException:
                _release_claim(worker)
                raise
            tab_held = False
            try:
                if dispatch_lock is not worker.lock:
                    await asyncio.wait_for(worker.lock.acquire(), timeout=max(0.001, self._remaining(t0)))
                    tab_held = True
            except BaseException:
                dispatch_lock.release()
                _release_claim(worker)
                raise
            if not self.circuits.allow(_circuit_key(worker)):
                if tab_held:
                    worker.lock.release()
                dispatch_lock.release()
                _release_claim(worker)
                attempted.add(id(worker))
                continue
            attempted.add(id(worker))
            tried += 1
            try:
                meta = runmeta.get()
                if requested_model.lower() in cfg.DEEPSEEK_MODEL_ALIASES:
                    meta["upstream_model"] = requested_model.lower()
                try:
                    log.info(
                        "dispatch model=%s port=%d tab=%s requested=%s health=%.2f",
                        worker.model_name, worker.browser_port, worker.short_tab,
                        requested_model, worker.health_score,
                    )
                    meta["dispatch_wait_ms"] = round((time.monotonic() - t0) * 1000)
                    ans, images = await asyncio.wait_for(
                        worker.execute_prompt(
                            prompt_text, timeout=timeout_per_worker,
                            attachment_paths=attachment_paths,
                            images_only=images_only, want_images=want_images),
                        # The adapter enforces the per-tab limit itself and may extend it
                        # while the answer is still growing; this outer bound only catches
                        # a tab that hangs outright.
                        timeout=max(0.001, min(max(float(timeout_per_worker), cfg.ANSWER_MAX_SECONDS) + 15,
                                               self._remaining(t0))),
                    )
                    if (ans and ans.strip()) or images:
                        if images:
                            for tab in self._account_tabs(worker) or [worker]:
                                tab.image_fail_streak = 0
                            self._note_drawn(worker, refused_by.values())
                        latency = (time.monotonic() - t0) * 1000
                        self.circuits.record_success(_circuit_key(worker))
                        self.metrics.record_success(worker.model_name, latency)
                        resp_model = requested_model if requested_model.lower() in cfg.DEEPSEEK_MODEL_ALIASES else worker.model_name
                        return (worker.adapter.clean_text(ans or ""), resp_model,
                                worker, images)
                    last_error = f"{worker.model_name}: empty answer"
                    log.warning("worker_failed %s (port %d)", last_error, worker.browser_port)
                    broke += 1
                    picture_failed(worker)
                    self.circuits.record_failure(_circuit_key(worker))
                    self.metrics.record_failure(worker.model_name)
                except asyncio.CancelledError:
                    self.circuits.get(_circuit_key(worker)).release_probe()
                    raise
                except asyncio.TimeoutError:
                    broke += 1
                    failed_ports.add(worker.browser_port)
                    # A second Gemini account often hits the same first-token delay.
                    # If a compatible stand-in is already configured, avoid another
                    # full timeout; unavailable stand-ins still fall through to Gemini.
                    gemini_timed_out = requested_model.lower() == "gemini"
                    worker.set_cooldown(30, reason="timeout")
                    picture_failed(worker)
                    last_error = f"{worker.model_name} (port {worker.browser_port}): timeout"
                    log.warning(last_error)
                    self.circuits.record_failure(_circuit_key(worker))
                    self.metrics.record_failure(worker.model_name)
                except ImageRefused as e:
                    self.circuits.record_success(_circuit_key(worker))
                    refused_by[worker.browser_port] = worker
                    # A provider that names its rules has decided about the picture. An answer without a reason may be
                    # one account's own fault (2026-12-26: a ChatGPT account without pictures), and with two providers
                    # in the game each of them deserves a working account: one more try.
                    ruled = ruled or getattr(e, "reason", "") in ("content", "people", "age")
                    spread = len({w.model_name for w in refused_by.values()}) > 1 and not ruled
                    if len(refused_by) >= max(1, cfg.IMAGE_REFUSAL_TRIES) + spread:
                        log.warning("image refused by %s (port %d), %d account(s) refused: final",
                                    worker.model_name, worker.browser_port, len(refused_by))
                        raise Refused(REFUSED_MESSAGE) from e
                    log.warning("image refused by %s (port %d): trying another account",
                                worker.model_name, worker.browser_port)
                except Exception as e:
                    broke += 1
                    failed_ports.add(worker.browser_port)
                    last_error = f"{worker.model_name}: {e}"
                    log.warning("worker_failed %s", last_error)
                    self.circuits.record_failure(_circuit_key(worker))
                    self.metrics.record_failure(worker.model_name)
            finally:
                if tab_held:
                    worker.lock.release()
                dispatch_lock.release()
                _release_claim(worker)
                # SPEED: prepare a clean chat in the background for the next request; not when a
                # request is already waiting for this model, which would wait for the preparation
                if (cfg.PREWARM_ENABLED and hasattr(worker, "prewarm")
                        and not any(self._waiting.get(m) for m in (requested_model, worker.model_name, "auto"))):
                    worker.prewarm_task = asyncio.get_event_loop().create_task(worker.prewarm())

        if refused_by and broke:
            # 2026-12-07: one account refused two photo edits, the next three could not attach the
            # file or timed out, and the client read "the model refused" though only one account
            # had. A refusal is final only when two accounts refuse (above) or no other one was
            # left; otherwise the request failed, and the client is told to try again.
            log.warning("image refused by %d account(s), %d other attempt(s) failed: not a refusal",
                        len(refused_by), broke)
            raise UpstreamFailed("The model did not return an answer. Try again shortly.")
        if refused_by:
            # An account refused and no other account could take it: the refusal is the answer
            # the client can act on.
            log.warning("image refused by %d account(s), no other account drew it", len(refused_by))
            raise Refused(REFUSED_MESSAGE)

        if _stream_committed():
            log.warning("dispatch stopped: answer already partly streamed, last=%s", last_error or "-")
            raise UpstreamFailed("The model's answer broke off midway. Try again.")

        # Nobody answered. If the fault is transient (the worker is now in a short
        # cooldown), wait and retry once; only then return an error.
        if tried and not retried:
            wait = self._soonest_cooldown(self.pick_candidates(requested_model, require))
            if (wait is not None and wait <= cfg.MAX_COOLDOWN_WAIT
                    and wait + timeout_per_worker < self._remaining(t0)):
                log.info("waiting %.1fs before retry (model=%s)", wait, requested_model)
                await asyncio.sleep(wait + 0.2)
                return await self._dispatch(
                    prompt_text, requested_model, timeout_per_worker, t0, retried=True,
                    require=require, attachment_paths=attachment_paths,
                    images_only=images_only, want_images=want_images, spill_to=spill_to)

        # If the instance froze, self-heal is restarting it. Returning 503 then
        # would be wrong: HOLD the request and wait for recovery. For streaming
        # responses the client keeps getting keep-alives ("thinking") meanwhile,
        # so the connection does not drop.
        if not healed and self._remaining(t0) > timeout_per_worker + 10:
            recovered = await self._wait_for_recovery(requested_model, require, failed_ports,
                                                      deadline=t0 + cfg.REQUEST_DEADLINE - timeout_per_worker)
            if recovered:
                log.info("instance recovered, resending request (model=%s)",
                         requested_model)
                return await self._dispatch(
                    prompt_text, requested_model, timeout_per_worker, t0, retried=True,
                    healed=True, require=require, attachment_paths=attachment_paths,
                    images_only=images_only, want_images=want_images, spill_to=spill_to)

        # Internal details (provider name, port) go to the log only, never to the client.
        log.warning("dispatch finished: attempts=%d busy=%s last=%s",
                    tried, waited_busy, last_error or "-")
        if tried:
            raise UpstreamFailed("The model did not return an answer. Try again shortly.")
        if waited_busy:
            raise Busy("The model is busy — the queue wait ran out. Try again shortly.")
        raise NoWorker("The model is unavailable right now. Try again shortly.")
