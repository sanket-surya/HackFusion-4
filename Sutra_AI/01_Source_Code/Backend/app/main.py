"""FastAPI application entrypoint using modular core, middleware, API, ML, and task layers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.routes.audit import router as audit_router
from backend.app.api.routes.auth import router as auth_router
from backend.app.api.routes.catalog import router as catalog_router
from backend.app.api.routes.chat import router as chat_router
from backend.app.api.routes.email_notifications import router as email_notifications_router
from backend.app.api.routes.extensions import router as extensions_router
from backend.app.api.routes.grievances import router as grievances_router
from backend.app.api.routes.health import router as health_router
from backend.app.api.routes.intake import router as intake_router
from backend.app.api.routes.operations import router as operations_router
from backend.app.api.routes.review_queue import router as review_queue_router
from backend.app.api.routes.traces import router as traces_router
from backend.app.api.routes.translation import router as translation_router
from backend.app.api.routes.whatsapp import router as whatsapp_router
from backend.app.api.routes.work_orders import router as work_orders_router
from backend.app.core.config import get_settings
from backend.app.core.exceptions import DomainError
from backend.app.core.logging import configure_logging
from backend.app.db.session import get_session_factory, init_db, system_rls_context
from backend.app.middleware import install_correlation_middleware, install_rate_limit_middleware
from backend.app.ml.model_loader import ensure_classifier_ready
from backend.app.tasks import start_sla_monitor, stop_sla_monitor
from scripts.seed_datasets import seed_database

_SPA_PREFIXES = ("citizen", "complaints", "track", "drafts", "officer", "login", "register")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize schema, seed reference datasets, validate ML model, and start scheduler."""
    configure_logging()
    settings = get_settings()
    init_db(settings)
    factory = get_session_factory(settings)
    with factory() as session, system_rls_context(session):
        seed_database(session, settings=settings)

    # Load and validate ML sensitive-case classifier once on startup
    ensure_classifier_ready(settings)

    # Start background SLA monitor (gracefully degrades if apscheduler not installed)
    scheduler = start_sla_monitor(factory, settings)
    yield
    stop_sla_monitor(scheduler)


class _ImmutableStaticFiles(StaticFiles):
    """Serve Vite content-hashed assets with immutable long-lived browser caching."""

    async def get_response(self, path: str, scope):  # type: ignore[override]
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        return response


def create_app() -> FastAPI:
    """Create configured FastAPI application."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.2.0",
        description=(
            "Sutra AI (HackFusion 4.0) — Agentic AI for Intelligent Grievance Redressal. "
            "Synthetic hackathon prototype; external contacts/webhooks are never contacted."
        ),
        lifespan=lifespan,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    install_rate_limit_middleware(
        app,
        enabled=settings.intake_rate_limit_enabled,
        max_requests_per_minute=settings.intake_rate_limit_per_minute,
    )
    install_correlation_middleware(app)

    @app.exception_handler(DomainError)
    async def domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(ValueError)
    async def domain_value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(catalog_router)
    app.include_router(intake_router)
    app.include_router(grievances_router)
    app.include_router(review_queue_router)
    app.include_router(work_orders_router)
    app.include_router(operations_router)
    app.include_router(audit_router)
    app.include_router(traces_router)
    app.include_router(translation_router)
    app.include_router(chat_router)
    app.include_router(email_notifications_router)
    app.include_router(whatsapp_router)
    app.include_router(extensions_router)

    dist_dir = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        app.mount(
            "/assets",
            _ImmutableStaticFiles(directory=str(assets_dir)),
            name="frontend-assets",
        )

    @app.get("/favicon.svg", include_in_schema=False)
    @app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon() -> HTMLResponse:
        fav_file = dist_dir / "favicon.svg"
        if not fav_file.is_file():
            raise HTTPException(status_code=404, detail="Favicon not built.")
        return HTMLResponse(
            content=fav_file.read_text(encoding="utf-8"),
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/sw.js", include_in_schema=False)
    def serve_service_worker() -> HTMLResponse:
        sw_file = dist_dir / "sw.js"
        if not sw_file.is_file():
            raise HTTPException(status_code=404, detail="Service worker not built.")
        return HTMLResponse(
            content=sw_file.read_text(encoding="utf-8"),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def serve_manifest() -> HTMLResponse:
        manifest_file = dist_dir / "manifest.webmanifest"
        if not manifest_file.is_file():
            raise HTTPException(status_code=404, detail="Manifest not built.")
        return HTMLResponse(
            content=manifest_file.read_text(encoding="utf-8"),
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/{spa_path:path}", response_class=HTMLResponse, include_in_schema=False)
    def serve_frontend_spa(spa_path: str, request: Request) -> HTMLResponse:
        clean = spa_path.lstrip("/")
        if (
            dist_dir.joinpath("index.html").is_file()
            and any(clean == p or clean.startswith(f"{p}/") for p in _SPA_PREFIXES)
            and "text/html" in request.headers.get("accept", "").lower()
        ):
            return HTMLResponse(
                content=dist_dir.joinpath("index.html").read_text(encoding="utf-8"),
                status_code=200,
                headers={"Cache-Control": "no-cache"},
            )
        raise HTTPException(status_code=404, detail="Not Found")

    return app


app = create_app()
