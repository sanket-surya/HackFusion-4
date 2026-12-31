"""Thread-safe sliding-window rate limiter middleware for AI/intake routes."""

from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

RATE_LIMITED_PATHS = frozenset(
    {
        "/api/intake/draft",
        "/api/intake/voice",
        "/api/translate",
        "/api/chat",
        "/api/auth/login",
        "/api/auth/register",
    }
)


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client IP."""

    def __init__(self, max_requests: int, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, client_key: str) -> tuple[bool, int]:
        """Record a hit if within limit; return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[client_key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, math.ceil(self.window_seconds - (now - bucket[0])))
                return False, retry_after
            bucket.append(now)
            return True, 0


def install_rate_limit_middleware(
    app: FastAPI,
    *,
    enabled: bool,
    max_requests_per_minute: int,
    paths: frozenset[str] = RATE_LIMITED_PATHS,
) -> SlidingWindowRateLimiter:
    """Register HTTP middleware enforcing per-IP sliding-window limits."""
    limiter = SlidingWindowRateLimiter(max_requests=max_requests_per_minute, window_seconds=60.0)

    @app.middleware("http")
    async def rate_limit_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if enabled and request.method != "OPTIONS" and request.url.path in paths:
            client_ip = request.client.host if request.client else "unknown"
            allowed, retry_after = limiter.allow(client_ip)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": "Rate limit exceeded. Please wait before trying again."
                    },
                    headers={"Retry-After": str(retry_after)},
                )
        return await call_next(request)

    return limiter
