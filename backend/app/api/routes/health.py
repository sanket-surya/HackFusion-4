"""Health and system status endpoints."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import CategoryMaster, DepartmentDirectory, Grievance, GrievanceHistory
from backend.app.db.session import get_db

router = APIRouter(tags=["health"])


@router.get("/", response_model=None)
def api_root(request: Request) -> HTMLResponse | JSONResponse:
    """Serve Sutra Portal for browsers (`Accept: text/html`) or API overview JSON."""
    accept = request.headers.get("accept", "").lower()
    if "text/html" in accept:
        for candidate in ("Index.html", "Frontend civictriage_municipal_services_portal.html"):
            if (_REPO_ROOT / candidate).is_file():
                return serve_portal()

    settings = get_settings()
    return JSONResponse(
        content={
            "service": settings.app_name,
            "status": "ok",
            "portal_url": "/portal",
            "docs_url": "/docs",
            "redoc_url": "/redoc",
            "openapi_url": "/openapi.json",
            "health_url": "/api/health",
            "endpoints": {
                "portal": "GET /portal",
                "intake_draft": "POST /api/intake/draft",
                "intake_voice": "POST /api/intake/voice",
                "intake_status": "GET /api/intake/status/{grievance_id}",
                "submit_grievance": "POST /api/grievances",
                "list_grievances": "GET /api/grievances",
                "grievance_detail": "GET /api/grievances/{id}",
                "review_queue": "GET /api/review-queue",
                "work_orders": "GET / POST /api/work-orders",
                "hotspots": "GET /api/analytics/hotspots",
                "metrics": "GET /api/operations/metrics",
                "audit_logs": "GET /api/audit-logs",
                "traces": "GET /api/traces/{trace_or_grievance_id}",
                "categories": "GET /api/categories",
                "departments": "GET /api/departments",
            },
        }
    )


@router.get("/health")
@router.get("/api/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, object]:
    """Detailed health check: DB latency, LLM circuit breaker, Redis, Langfuse, SLA monitor."""
    settings = get_settings()

    # --- DB check with latency ---
    db_status: dict[str, object]
    try:
        t0 = time.perf_counter()
        categories = db.scalar(select(func.count()).select_from(CategoryMaster)) or 0
        departments = db.scalar(select(func.count()).select_from(DepartmentDirectory)) or 0
        history = db.scalar(select(func.count()).select_from(GrievanceHistory)) or 0
        active_grievances = db.scalar(select(func.count()).select_from(Grievance)) or 0
        db_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        db_status = {
            "status": "ok",
            "backend": "postgresql_pgvector" if settings.is_postgres else "sqlite_local_fallback",
            "latency_ms": db_latency_ms,
            "seeded_counts": {
                "categories": categories,
                "departments": departments,
                "history_records": history,
                "active_grievances": active_grievances,
            },
        }
    except Exception as exc:
        db_status = {"status": "error", "detail": str(exc)}

    # --- LLM + circuit breaker (scoped strictly to LLM breakers) ---
    llm_status: dict[str, object]
    all_breakers: dict[str, dict[str, object]] = {}
    try:
        from backend.app.services.circuit_breaker import (
            get_all_breaker_states,
            get_circuit_breaker,
        )

        cb = get_circuit_breaker()
        all_breakers = get_all_breaker_states()
        llm_breakers = {
            k: v for k, v in all_breakers.items() if k in {"llm", "qwen", "gemini"}
        }
        any_open = cb.state == "OPEN" or any(
            info.get("state") == "OPEN" for info in llm_breakers.values()
        )
        llm_status = {
            "status": "degraded" if any_open else "ok",
            "provider": settings.active_llm_mode,
            "circuit_breaker": cb.state,
            "failure_count": cb.failure_count,
            "providers": llm_breakers,
        }
        if any_open:
            llm_status["note"] = "Circuit OPEN — automatic failover/local fallback active"
    except Exception as exc:
        llm_status = {"status": "unknown", "detail": str(exc)}

    # --- Redis / cache ---
    redis_url = settings.redis_url.strip()
    cache_status: dict[str, object]
    if redis_url:
        try:
            import redis as _redis

            r = _redis.from_url(redis_url, socket_connect_timeout=0.5)
            r.ping()
            cache_status = {"status": "ok", "mode": "redis", "url_configured": True}
        except Exception as exc:
            cache_status = {
                "status": "degraded",
                "mode": "in_memory_ttl_fallback",
                "reason": str(exc),
            }
    else:
        cache_status = {
            "status": "ok",
            "mode": "in_memory_ttl_fallback",
            "reason": "REDIS_URL not configured",
        }

    # --- Langfuse ---
    lf_status: dict[str, object] = {
        "status": "ok",
        "mode": "langfuse_sdk" if settings.langfuse_configured else "local_json_fallback",
    }

    # --- SLA monitor ---
    sla_mon_status: dict[str, object]
    try:
        from backend.app.services.sla_monitor import get_monitor_status

        mon = get_monitor_status()
        sla_mon_status = {
            "status": "ok" if mon["running"] else "stopped",
            "running": mon["running"],
            "last_run": mon["last_run"],
            "last_checked": mon["last_checked"],
            "last_updated": mon["last_updated"],
            "overdue_count": mon["overdue_count"],
        }
    except Exception as exc:
        sla_mon_status = {"status": "unknown", "detail": str(exc)}

    # --- Sensitive-case ML classifier ---
    ml_status: dict[str, object]
    try:
        from backend.app.ml.sensitive_classifier import get_classifier_status

        ml_status = get_classifier_status(settings)
    except Exception as exc:
        ml_status = {"status": "unknown", "detail": str(exc)}

    stt_breakers = {
        k: v for k, v in all_breakers.items() if k in {"sarvam_stt", "gemini_audio"}
    }
    stt_degraded = any(info.get("state") == "OPEN" for info in stt_breakers.values())
    voice_status: dict[str, object] = {
        "status": "degraded" if stt_degraded else "ok",
        "provider": settings.active_voice_mode,
        "sarvam_model": settings.sarvam_stt_model if settings.sarvam_api_key.strip() else None,
        "breakers": stt_breakers,
    }
    embedding_status: dict[str, object] = {
        "status": "ok",
        "mode": "local_deterministic_384",
        "dim": settings.embedding_dim,
    }

    # Aggregate overall status
    overall = "ok"
    if db_status.get("status") == "error":
        overall = "error"
    elif llm_status.get("status") == "degraded" or cache_status.get("status") == "degraded":
        overall = "degraded"

    return {
        "status": overall,
        "app_name": settings.app_name,
        "version": "0.1.0",
        "demo_mode": settings.demo_mode,
        "checks": {
            "db": db_status,
            "llm_provider": llm_status,
            "voice_stt": voice_status,
            "embeddings": embedding_status,
            "cache": cache_status,
            "langfuse": lf_status,
            "sla_monitor": sla_mon_status,
            "sensitive_classifier": ml_status,
        },
        "disclaimer": (
            "All dataset records, SLAs, department contacts, and work orders are synthetic "
            "demonstration artifacts; external contacts/webhooks are never called."
        ),
    }


_REPO_ROOT = Path(__file__).resolve().parents[4]


@router.get("/portal", response_class=HTMLResponse, include_in_schema=False)
def serve_portal() -> HTMLResponse:
    """Serve the Sutra Municipal Services Portal static HTML UI without altering its stack."""
    for candidate in ("Index.html", "Frontend civictriage_municipal_services_portal.html"):
        portal_path = _REPO_ROOT / candidate
        if portal_path.is_file():
            return HTMLResponse(
                content=portal_path.read_text(encoding="utf-8"),
                status_code=200,
            )
    raise HTTPException(status_code=404, detail="Sutra portal HTML file not found.")
