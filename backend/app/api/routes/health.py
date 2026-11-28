"""Health and system status endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import CategoryMaster, DepartmentDirectory, GrievanceHistory
from backend.app.db.session import get_db

router = APIRouter(tags=["health"])


@router.get("/")
def api_root() -> dict[str, object]:
    """Return API overview and interactive documentation URLs."""
    settings = get_settings()
    return {
        "service": settings.app_name,
        "status": "ok",
        "docs_url": "/docs",
        "redoc_url": "/redoc",
        "openapi_url": "/openapi.json",
        "health_url": "/api/health",
        "endpoints": {
            "intake_draft": "POST /api/intake/draft",
            "submit_grievance": "POST /api/grievances",
            "list_grievances": "GET /api/grievances",
            "review_queue": "GET /api/review-queue",
            "incidents": "GET /api/incidents",
            "hotspots": "GET /api/analytics/hotspots",
            "notifications": "GET /api/notifications",
            "audit_logs": "GET /api/audit-logs",
            "traces": "GET /api/traces",
        },
    }


@router.get("/health")
@router.get("/api/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, object]:
    """Return service status, active storage/LLM/Langfuse modes, and seed counts."""
    settings = get_settings()
    categories = db.scalar(select(func.count()).select_from(CategoryMaster)) or 0
    departments = db.scalar(select(func.count()).select_from(DepartmentDirectory)) or 0
    history = db.scalar(select(func.count()).select_from(GrievanceHistory)) or 0

    db_backend = "postgresql_pgvector" if settings.is_postgres else "sqlite_local_fallback"
    lf_mode = "langfuse_sdk" if settings.langfuse_configured else "local_trace_fallback"

    return {
        "status": "ok",
        "app_name": settings.app_name,
        "demo_mode": settings.demo_mode,
        "database_backend": db_backend,
        "llm_mode": settings.active_llm_mode,
        "langfuse_mode": lf_mode,
        "redis_mode": "redis" if settings.redis_url.strip() else "in_memory_fallback",
        "seeded_counts": {
            "categories": categories,
            "departments": departments,
            "history": history,
        },
        "disclaimer": (
            "All dataset records, SLAs, department contacts, and work orders are synthetic "
            "demonstration artifacts; external contacts/webhooks are never called."
        ),
    }
