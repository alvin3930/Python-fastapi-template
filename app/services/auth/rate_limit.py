"""Small bounded, thread-safe sliding-window limiter for a single-process deployment.

This limiter is deliberately local and dependency-free. Put equivalent or stricter limits
at the reverse proxy/WAF when running multiple application processes or replicas.
"""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict, deque
from threading import Lock

from fastapi import HTTPException, status


class SlidingWindowRateLimiter:
    __slots__ = ("_lock", "_events", "_max_keys")

    def __init__(self, max_keys: int = 10_000) -> None:
        self._lock = Lock()
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._max_keys = max_keys

    @staticmethod
    def key(scope: str, address: str, identifier: str = "") -> str:
        raw = f"{scope}\0{address}\0{identifier}".casefold().encode("utf-8", "replace")
        return hashlib.sha256(raw).hexdigest()

    def enforce(self, key: str, *, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            events = self._events.get(key)
            if events is None:
                # O(1) LRU eviction keeps storage bounded even under high-cardinality
                # random-key traffic. Active keys move to the end on every access.
                if len(self._events) >= self._max_keys:
                    self._events.popitem(last=False)
                events = deque()
                self._events[key] = events
            else:
                self._events.move_to_end(key)
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= limit:
                retry_after = max(1, int(window_seconds - (now - events[0])))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many attempts. Please try again later.",
                    headers={"Retry-After": str(retry_after)},
                )
            events.append(now)


_rate_limiter: SlidingWindowRateLimiter | None = None
_rate_limiter_lock = Lock()


def get_rate_limiter(max_keys: int) -> SlidingWindowRateLimiter:
    global _rate_limiter
    with _rate_limiter_lock:
        if _rate_limiter is None or _rate_limiter._max_keys != max_keys:
            _rate_limiter = SlidingWindowRateLimiter(max_keys=max_keys)
        return _rate_limiter
