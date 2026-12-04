"""FastAPI application entrypoint."""

from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.app.api.routes.audit import router as audit_router
from backend.app.api.routes.catalog import router as catalog_router
from backend.app.api.routes.grievances import router as grievances_router
from backend.app.api.routes.health import router as health_router
from backend.app.api.routes.intake import router as intake_router
from backend.app.api.routes.operations import router as operations_router
from backend.app.api.routes.review_queue import router as review_queue_router
from backend.app.api.routes.traces import router as traces_router
from backend.app.api.routes.work_orders import router as work_orders_router
from backend.app.config import get_settings
from backend.app.db.session import get_session_factory, init_db
from scripts.seed_datasets import seed_database


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize schema, seed reference datasets, and start background services."""
    settings = get_settings()
    init_db(settings)
    factory = get_session_factory(settings)
    with factory() as session:
        seed_database(session, settings=settings)

    # Start background SLA monitor (gracefully degrades if apscheduler not installed)
    from backend.app.services.sla_monitor import start_sla_monitor, stop_sla_monitor

    scheduler = start_sla_monitor(factory, settings)
    yield
    stop_sla_monitor(scheduler)


_RATE_LIMITED_INTAKE_PATHS = frozenset({"/api/intake/draft", "/api/intake/voice"})


class _SlidingWindowRateLimiter:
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


def create_app() -> FastAPI:
    """Create configured FastAPI application."""
    settings = get_settings()
    rate_limiter = _SlidingWindowRateLimiter(
        max_requests=settings.intake_rate_limit_per_minute,
        window_seconds=60.0,
    )
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description=(
            "HackFusion 4.0 Agentic AI for Intelligent Grievance Redressal. "
            "Synthetic hackathon prototype; external contacts/webhooks are never contacted."
        ),
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def intake_rate_limit_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if (
            settings.intake_rate_limit_enabled
            and request.method != "OPTIONS"
            and request.url.path in _RATE_LIMITED_INTAKE_PATHS
        ):
            client_ip = request.client.host if request.client else "unknown"
            allowed, retry_after = rate_limiter.allow(client_ip)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": (
                            "Intake rate limit exceeded. Please wait before submitting again."
                        )
                    },
                    headers={"Retry-After": str(retry_after)},
                )
        return await call_next(request)

    @app.middleware("http")
    async def request_correlation_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = request.headers.get("X-Request-ID") or f"req-{uuid4().hex[:12]}"
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.2f}"
        return response

    @app.exception_handler(ValueError)
    async def domain_value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    app.include_router(health_router)
    app.include_router(catalog_router)
    app.include_router(intake_router)
    app.include_router(grievances_router)
    app.include_router(review_queue_router)
    app.include_router(work_orders_router)
    app.include_router(operations_router)
    app.include_router(audit_router)
    app.include_router(traces_router)
    return app


app = create_app()
