"""Fair request queue + optional rate limit for llama-server calls.

Multiple UI/agent/team requests can hit one local llama-server at once.  The
queue serializes them (configurable concurrency) and optionally enforces a
requests-per-minute limit.  It exposes live stats so the dashboard can show the
queue depth and served count.
"""
from __future__ import annotations

import contextlib
import heapq
import itertools
import threading
import time
from collections import deque
from typing import Any, Iterator, Optional


class RequestQueue:
    def __init__(self, max_concurrency: int = 1, rate_limit_per_minute: int = 0) -> None:
        self._cond = threading.Condition()
        self._max = max(1, int(max_concurrency or 1))
        self._rate = max(0, int(rate_limit_per_minute or 0))
        self._in_flight = 0
        self._served = 0
        self._waiting: list[tuple[int, int, float]] = []
        self._counter = itertools.count()
        self._recent: deque[float] = deque()

    def configure(self, max_concurrency: int = 1, rate_limit_per_minute: int = 0) -> None:
        with self._cond:
            self._max = max(1, int(max_concurrency or 1))
            self._rate = max(0, int(rate_limit_per_minute or 0))
            self._cond.notify_all()

    def acquire(self, *, priority: int = 0, timeout: Optional[float] = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        entry = (-int(priority), next(self._counter), time.monotonic())
        with self._cond:
            heapq.heappush(self._waiting, entry)
            try:
                while True:
                    now = time.monotonic()
                    # Rate limit: drop old timestamps and wait if window is full.
                    while self._recent and now - self._recent[0] >= 60.0:
                        self._recent.popleft()
                    rate_ok = self._rate <= 0 or len(self._recent) < self._rate
                    if self._waiting and self._waiting[0][1] == entry[1]:
                        if self._in_flight < self._max and rate_ok:
                            heapq.heappop(self._waiting)
                            self._in_flight += 1
                            self._served += 1
                            self._recent.append(now)
                            self._cond.notify_all()
                            return True
                    wait_for = 0.5
                    if self._rate > 0 and not rate_ok and self._recent:
                        wait_for = max(0.01, min(wait_for, 60.0 - (now - self._recent[0])))
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            self._remove_entry(entry[1])
                            return False
                        wait_for = min(wait_for, remaining)
                    self._cond.wait(timeout=wait_for)
            except BaseException:
                self._remove_entry(entry[1])
                self._cond.notify_all()
                raise

    def _remove_entry(self, seq: int) -> None:
        for i, item in enumerate(self._waiting):
            if item[1] == seq:
                self._waiting.pop(i)
                heapq.heapify(self._waiting)
                break

    def release(self) -> None:
        with self._cond:
            if self._in_flight > 0:
                self._in_flight -= 1
            self._cond.notify_all()

    @contextlib.contextmanager
    def slot(self, *, priority: int = 0, timeout: Optional[float] = None) -> Iterator[bool]:
        acquired = self.acquire(priority=priority, timeout=timeout)
        try:
            yield acquired
        finally:
            if acquired:
                self.release()

    def stats(self) -> dict[str, Any]:
        with self._cond:
            return {
                "in_flight": self._in_flight,
                "waiting": len(self._waiting),
                "max_concurrency": self._max,
                "rate_limit_per_minute": self._rate,
                "served": self._served,
            }


_queue: Optional[RequestQueue] = None
_lock = threading.Lock()


def get_request_queue() -> RequestQueue:
    global _queue
    if _queue is None:
        with _lock:
            if _queue is None:
                concurrency, rate = 1, 0
                try:
                    from app.config import get_config

                    cfg = get_config()
                    concurrency = cfg.get_int("ai_request_concurrency", 1)
                    rate = cfg.get_int("ai_rate_limit_per_minute", 0)
                except Exception:  # noqa: BLE001
                    pass
                _queue = RequestQueue(concurrency, rate)
    return _queue


@contextlib.contextmanager
def request_slot(priority: int = 0) -> Iterator[None]:
    """Best-effort queue slot; if the queue is unavailable just run."""
    try:
        queue = get_request_queue()
    except Exception:  # noqa: BLE001
        yield
        return
    with queue.slot(priority=priority):
        yield
