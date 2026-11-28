"""Catalog endpoints for categories, departments, and historical grievances."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import CategoryMaster, DepartmentDirectory, GrievanceHistory
from backend.app.db.session import get_db
from backend.app.schemas.catalog import CategoryOut, DepartmentOut, HistoricalGrievanceOut
from backend.app.services.cache import get_cache

router = APIRouter(prefix="/api", tags=["catalog"])

# Catalog data (categories, departments) rarely changes after initial seeding.
# Cache for 5 minutes; invalidated by any seeding run via key prefix.
_CATALOG_TTL = 300


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(db: Session = Depends(get_db)) -> list[CategoryOut]:
    """Return all category_master policy records (cached 5 min)."""

    def _load() -> list[dict]:
        rows = db.scalars(select(CategoryMaster).order_by(CategoryMaster.category_id)).all()
        return [CategoryOut.model_validate(r).model_dump(mode="json") for r in rows]

    cached = get_cache().get_or_compute(
        "catalog:categories", ttl_seconds=_CATALOG_TTL, compute=_load
    )
    return [CategoryOut.model_validate(r) for r in cached]


@router.get("/departments", response_model=list[DepartmentOut])
def list_departments(db: Session = Depends(get_db)) -> list[DepartmentOut]:
    """Return all synthetic department_directory routing records (cached 5 min)."""

    def _load() -> list[dict]:
        rows = db.scalars(
            select(DepartmentDirectory).order_by(DepartmentDirectory.department_id)
        ).all()
        return [DepartmentOut.model_validate(r).model_dump(mode="json") for r in rows]

    cached = get_cache().get_or_compute(
        "catalog:departments", ttl_seconds=_CATALOG_TTL, compute=_load
    )
    return [DepartmentOut.model_validate(r) for r in cached]


@router.get("/grievances/history", response_model=list[HistoricalGrievanceOut])
def list_historical_grievances(
    q: str | None = Query(default=None, description="Keyword search across complaint/locality"),
    category_id: str | None = Query(default=None),
    taluka: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[HistoricalGrievanceOut]:
    """Search synthetic historical cases (sensitive text masked for public safety)."""
    stmt = select(GrievanceHistory)
    if category_id:
        stmt = stmt.where(GrievanceHistory.category_id == category_id)
    if taluka:
        stmt = stmt.where(GrievanceHistory.broad_location_taluka.ilike(f"%{taluka}%"))
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            GrievanceHistory.complaint_text.ilike(pattern)
            | GrievanceHistory.broad_location_locality.ilike(pattern)
            | GrievanceHistory.broad_location_taluka.ilike(pattern)
            | GrievanceHistory.subcategory.ilike(pattern)
        )
    stmt = stmt.order_by(GrievanceHistory.submission_date.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    result: list[HistoricalGrievanceOut] = []
    for row in rows:
        item = HistoricalGrievanceOut.model_validate(row)
        if item.sensitive or item.identity_hiding:
            item.complaint_text = (
                f"[REDACTED SENSITIVE RECORD] {item.category} - {item.subcategory} "
                f"in {item.broad_location_taluka}"
            )
        result.append(item)
    return result
