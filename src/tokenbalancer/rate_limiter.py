import math
import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    last_refill: float


class RateLimiter:
    """Per-virtual-key token bucket, in-memory (single-process, see docs/ARCHITECTURE.md).

    A limit of 0 or less means unlimited — useful for an internal/admin-owned
    key that shouldn't be throttled.
    """

    def __init__(self) -> None:
        self._buckets: dict[str, _Bucket] = {}

    def check(self, key_id: str, limit_per_minute: int) -> tuple[bool, int]:
        """Returns (allowed, retry_after_seconds). retry_after is 0 when allowed."""
        if limit_per_minute <= 0:
            return True, 0

        now = time.monotonic()
        bucket = self._buckets.setdefault(key_id, _Bucket(tokens=float(limit_per_minute), last_refill=now))

        refill_rate = limit_per_minute / 60.0
        elapsed = now - bucket.last_refill
        bucket.tokens = min(limit_per_minute, bucket.tokens + elapsed * refill_rate)
        bucket.last_refill = now

        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return True, 0

        deficit = 1.0 - bucket.tokens
        retry_after = max(1, math.ceil(deficit / refill_rate))
        return False, retry_after
