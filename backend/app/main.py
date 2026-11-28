"""FastAPI application entrypoint."""

from __future__ import annotations

import time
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


def create_app() -> FastAPI:
    """Create configured FastAPI application."""
    settings = get_settings()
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
