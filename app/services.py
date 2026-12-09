"""Short-code generation and the Redis cache (with in-memory fallback).

Cache-aside pattern: redirects check Redis first, fall back to Postgres
on a miss, then populate the cache. If Redis is down or unset, a
thread-safe in-memory dict with TTLs is used instead, so the API still
works locally without any external service.
"""
import json
import secrets
import string
import threading
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Link

_ALPHABET = string.ascii_letters + string.digits
CODE_LENGTH = 6


def generate_code(length: int = CODE_LENGTH) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def generate_unique_code(db: Session, length: int = CODE_LENGTH) -> str:
    """Random base62 code, retried on collision (DB unique constraint
    is the final guard -- see routers/links.py)."""
    for _ in range(10):
        code = generate_code(length)
        if db.query(Link).filter(Link.code == code).first() is None:
            return code
    # Extremely unlikely; fall back to a longer code.
    return generate_code(length + 2)


# ---------------------------------------------------------------- cache
class _MemoryCache:
    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> str | None:
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return None
            value, expires = item
            if expires is not None and time.time() > expires:
                del self._store[key]
                return None
            return value

    def set(self, key: str, value: str, ttl: int | None = None) -> None:
        expires = time.time() + ttl if ttl else None
        with self._lock:
            self._store[key] = (value, expires)

    def delete(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


class Cache:
    """Redis-backed cache, falling back to memory when Redis is down."""

    def __init__(self) -> None:
        self._redis = None
        self._memory = _MemoryCache()
        self._tried_redis = False

    @property
    def redis_available(self) -> bool:
        self._ensure_redis()
        return self._redis is not None

    def _ensure_redis(self) -> None:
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

    def get(self, key: str) -> str | None:
        self._ensure_redis()
        if self._redis is not None:
            try:
                return self._redis.get(key)
            except Exception:
                return self._memory.get(key)
        return self._memory.get(key)

    def set(self, key: str, value: str, ttl: int | None = None) -> None:
        self._ensure_redis()
        if self._redis is not None:
            try:
                self._redis.set(key, value, ex=ttl)
                return
            except Exception:
                pass
        self._memory.set(key, value, ttl=ttl)

    def delete(self, key: str) -> None:
        self._ensure_redis()
        if self._redis is not None:
            try:
                self._redis.delete(key)
            except Exception:
                pass
        self._memory.delete(key)

    def clear(self) -> None:
        self._memory.clear()
        self._tried_redis = False
        self._redis = None


cache = Cache()


def link_cache_key(code: str) -> str:
    return f"link:{code}"


def cache_link(link: Link) -> None:
    """Store the redirect target in cache (JSON, so expiry travels too)."""
    payload = {
        "id": link.id,
        "original_url": link.original_url,
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
    }
    ttl = settings.cache_ttl
    if link.expires_at:
        expires = link.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        remaining = int((expires - datetime.now(timezone.utc)).total_seconds())
        if remaining <= 0:
            return
        ttl = min(ttl, remaining)
    cache.set(link_cache_key(link.code), json.dumps(payload), ttl=ttl)


def get_cached_link(code: str) -> dict | None:
    raw = cache.get(link_cache_key(code))
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
