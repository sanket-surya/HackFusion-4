"""Lightweight TTL cache with optional Redis backend and safe in-memory fallback."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from backend.app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class HybridTTLCache:
    """Uses Redis when configured/reachable and gracefully falls back to an in-memory TTL store."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mem: dict[str, tuple[float, str]] = {}
        self._redis_clients: dict[str, Any] = {}
        self._redis_retry_after: dict[str, float] = {}

    def _get_redis(self, settings: Settings) -> Any | None:
        url = settings.redis_url.strip()
        if not url:
            return None
        if url in self._redis_clients:
            return self._redis_clients[url]
        now = time.monotonic()
        if self._redis_retry_after.get(url, 0.0) > now:
            return None
        try:
            import redis

            client = redis.from_url(url, decode_responses=True, socket_connect_timeout=0.5)
            client.ping()
            self._redis_clients[url] = client
            self._redis_retry_after.pop(url, None)
            return client
        except Exception as exc:
            self._redis_retry_after[url] = now + 30.0
            logger.debug("Redis unavailable (%s); backing off 30s to in-memory TTL cache.", exc)
            return None

    def get_or_compute(
        self,
        key: str,
        *,
        ttl_seconds: int,
        compute: Callable[[], Any],
        settings: Settings | None = None,
    ) -> Any:
        """Return cached JSON-serializable payload or compute, cache, and return it."""
        cfg = settings or get_settings()
        redis_client = self._get_redis(cfg)
        if redis_client is not None:
            try:
                raw = redis_client.get(key)
                if raw is not None:
                    return json.loads(raw)
            except Exception as exc:
                logger.debug("Redis read skipped (%s)", exc)

        now = time.monotonic()
        with self._lock:
            entry = self._mem.get(key)
            if entry is not None:
                expires_at, raw = entry
                if expires_at > now:
                    return json.loads(raw)
                self._mem.pop(key, None)

        value = compute()
        serialized = json.dumps(value, default=str)
        with self._lock:
            self._mem[key] = (now + ttl_seconds, serialized)

        if redis_client is not None:
            try:
                redis_client.setex(key, ttl_seconds, serialized)
            except Exception as exc:
                logger.debug("Redis write skipped (%s)", exc)
        return json.loads(serialized)

    def invalidate_prefix(self, prefix: str, *, settings: Settings | None = None) -> None:
        """Invalidate all cached keys matching a prefix (e.g. after DB mutations)."""
        with self._lock:
            keys = [k for k in self._mem if k.startswith(prefix)]
            for k in keys:
                self._mem.pop(k, None)

        cfg = settings or get_settings()
        redis_client = self._get_redis(cfg)
        if redis_client is not None:
            try:
                for rk in redis_client.scan_iter(match=f"{prefix}*"):
                    redis_client.delete(rk)
            except Exception as exc:
                logger.debug("Redis invalidate skipped (%s)", exc)

    def clear(self) -> None:
        """Clear local in-memory cache (helpful across isolated tests)."""
        with self._lock:
            self._mem.clear()


_CACHE = HybridTTLCache()


def get_cache() -> HybridTTLCache:
    """Return process-wide HybridTTLCache singleton."""
    return _CACHE
