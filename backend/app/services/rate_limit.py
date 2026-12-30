"""Per-IP rate limiting: in-memory token buckets.

One bucket per client IP: capacity ``limit`` tokens, refilling at
``limit`` tokens per minute. A request costs one token; an empty
bucket means 429 with a Retry-After derived from the refill rate.

In-memory and per-process by design — this is a single-instance
free-tier deployment, and the limiter's job is to stop one client
from burning the shared LLM quota, not to be a distributed quota
system. The clock is injectable so tests never wait.

Keys are per identity (verified signed-in user id, else client
IP) per endpoint group, so uploads cannot starve chat. Buckets
are hard-bounded at MAX_BUCKETS: full (idle) buckets are evicted
first, then least-recently-used buckets, so rotating keys cannot
grow memory forever even when every bucket is partly spent.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict


class TokenBucket:
    def __init__(self, capacity: float, refill_per_second: float,
                 now=time.monotonic) -> None:
        self.capacity = capacity
        self.refill_per_second = refill_per_second
        self._now = now
        self.tokens = capacity
        self._updated = now()

    def _refill(self) -> None:
        current = self._now()
        elapsed = max(0.0, current - self._updated)
        self.tokens = min(self.capacity,
                          self.tokens + elapsed * self.refill_per_second)
        self._updated = current

    def allow(self) -> bool:
        """Take one token if available."""
        self._refill()
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False

    def retry_after_seconds(self) -> float:
        """Seconds until at least one token is available again."""
        self._refill()
        if self.tokens >= 1:
            return 0.0
        if self.refill_per_second <= 0:
            return 60.0
        return (1 - self.tokens) / self.refill_per_second


class RateLimiter:
    """A TokenBucket per key, created on first use."""

    MAX_BUCKETS = 10_000

    def __init__(self, limit_per_minute: int, now=time.monotonic) -> None:
        self.limit_per_minute = limit_per_minute
        self._now = now
        self._buckets: OrderedDict[str, TokenBucket] = OrderedDict()
        self._lock = threading.Lock()

    def _bucket(self, key: str) -> TokenBucket:
        bucket = self._buckets.get(key)
        if bucket is not None:
            self._buckets.move_to_end(key)
            return bucket
        if len(self._buckets) >= self.MAX_BUCKETS:
            self._evict_idle()
        # Hard cap: idle eviction alone cannot bound memory when
        # an attacker rotates keys faster than buckets refill, so
        # evict least-recently-used buckets until there is room.
        # An evicted client simply starts with a fresh bucket.
        while len(self._buckets) >= self.MAX_BUCKETS:
            self._buckets.popitem(last=False)
        bucket = TokenBucket(capacity=float(self.limit_per_minute),
                             refill_per_second=self.limit_per_minute / 60,
                             now=self._now)
        self._buckets[key] = bucket
        return bucket

    def _evict_idle(self) -> None:
        """Drop buckets that have refilled to full — they carry no
        limiting state, so evicting them changes nothing for the
        client, and the table stays bounded under key rotation."""
        idle = [key for key, bucket in self._buckets.items()
                if bucket.retry_after_seconds() == 0.0
                and bucket.tokens >= bucket.capacity]
        for key in idle:
            del self._buckets[key]

    def allow(self, key: str) -> bool:
        if self.limit_per_minute <= 0:
            return True
        with self._lock:
            return self._bucket(key).allow()

    def retry_after_seconds(self, key: str) -> int:
        if self.limit_per_minute <= 0:
            return 0
        with self._lock:
            return max(1, round(self._bucket(key).retry_after_seconds()))
