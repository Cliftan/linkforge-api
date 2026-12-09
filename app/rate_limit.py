"""Per-IP rate limiting: Redis sliding window, in-memory fallback.

Redis uses a sorted set per key (timestamps as scores): prune entries
older than the window, count the remainder, add the current request.
In memory, the same logic runs on a deque per key. Both return a
429-style decision; the router turns it into an HTTP 429 with
Retry-After.
"""
import threading
import time
from collections import defaultdict, deque

from fastapi import Request

from app.config import settings


class RateLimitExceeded(Exception):
    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after
        super().__init__(f"Rate limit exceeded, retry after {retry_after}s")


class RateLimiter:
    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit = limit
        self.window = window_seconds
        self._memory: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._redis = None
        self._tried_redis = False

    def _ensure_redis(self):
        if self._tried_redis:
            return
        self._tried_redis = True
        try:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(
                settings.redis_url,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
                decode_responses=True,
            )
            client.ping()
            self._redis = client
        except Exception:
            self._redis = None

    def _check_redis(self, key: str) -> None:
        now = time.time()
        pipe = self._redis.pipeline()
        pipe.zremrangebyscore(key, 0, now - self.window)
        pipe.zcard(key)
        pipe.zadd(key, {str(now): now})
        pipe.expire(key, self.window)
        _, count, _, _ = pipe.execute()
        if count >= self.limit:
            raise RateLimitExceeded(self.window)

    def _check_memory(self, key: str) -> None:
        now = time.time()
        with self._lock:
            bucket = self._memory[key]
            while bucket and bucket[0] <= now - self.window:
                bucket.popleft()
            if len(bucket) >= self.limit:
                raise RateLimitExceeded(self.window)
            bucket.append(now)

    def check(self, key: str) -> None:
        self._ensure_redis()
        if self._redis is not None:
            try:
                self._check_redis(key)
                return
            except RateLimitExceeded:
                raise
            except Exception:
                pass
        self._check_memory(key)

    def reset(self) -> None:
        with self._lock:
            self._memory.clear()
        self._tried_redis = False
        self._redis = None


# One limiter per endpoint family; tests lower .limit and call .reset().
create_limiter = RateLimiter(
    settings.rate_limit_create, settings.rate_limit_create_window
)
redirect_limiter = RateLimiter(
    settings.rate_limit_redirect, settings.rate_limit_redirect_window
)


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_create_limit(request: Request) -> None:
    create_limiter.check(f"rl:create:{client_ip(request)}")


def check_redirect_limit(request: Request) -> None:
    redirect_limiter.check(f"rl:redirect:{client_ip(request)}")
