"""Dynamic, database-driven catalog endpoints for departments, categories, and capabilities."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import (
    ActorContext,
    get_actor_context,
    get_actor_db,
    get_db,
    require_admin,
)
from backend.app.db.models import (
    CategoryMaster,
    DepartmentCapability,
    DepartmentDirectory,
    GrievanceHistory,
)
from backend.app.schemas.catalog import CategoryOut, DepartmentOut, HistoricalGrievanceOut
from backend.app.services.cache import get_cache

router = APIRouter(prefix="/api", tags=["catalog"])

_CATALOG_TTL = 300


class DepartmentCreateRequest(BaseModel):
    department_id: str = Field(..., min_length=2, max_length=16)
    department_name: str = Field(..., min_length=2, max_length=200)
    service_scope: str = Field(..., min_length=2)
    jurisdiction_type: str = Field(default="DISTRICT", max_length=64)
    jurisdiction_mapping: str = Field(default="ALL")
    contact_email_demo: str = Field(default="demo-dept@example.invalid", max_length=200)
    contact_channel: str = Field(default="DEMO_QUEUE", max_length=100)
    mock_webhook_id: str | None = Field(default=None, max_length=64)
    notes: str = Field(default="")


class DepartmentUpdateRequest(BaseModel):
    department_name: str | None = None
    service_scope: str | None = None
    jurisdiction_type: str | None = None
    jurisdiction_mapping: str | None = None
    is_active: bool | None = None
    notes: str | None = None


class CategoryCreateRequest(BaseModel):
    category_id: str = Field(..., min_length=2, max_length=16)
    category: str = Field(..., min_length=2, max_length=120)
    subcategory: str = Field(..., min_length=2, max_length=200)
    responsible_department_id: str = Field(..., min_length=2, max_length=16)
    default_assignee: str | None = Field(default=None, max_length=200)
    sla_days: int = Field(default=5, ge=1, le=180)
    sensitive: bool = False
    identity_hiding: bool = False
    default_priority: str = Field(default="MEDIUM")
    auto_resolution_allowed: bool = False
    policy_note: str = Field(default="Dynamic database-configured category policy.")


class CategoryUpdateRequest(BaseModel):
    category: str | None = None
    subcategory: str | None = None
    responsible_department_id: str | None = None
    default_assignee: str | None = None
    sla_days: int | None = Field(default=None, ge=1, le=180)
    sensitive: bool | None = None
    identity_hiding: bool | None = None
    default_priority: str | None = None
    auto_resolution_allowed: bool | None = None
    is_active: bool | None = None
    policy_note: str | None = None


class CapabilityCreateRequest(BaseModel):
    department_id: str = Field(..., min_length=2, max_length=16)
    category_id: str = Field(..., min_length=2, max_length=16)
    role_type: str = Field(default="SUPPORTING")
    notes: str = Field(default="")


def _invalidate_catalog_cache() -> None:
    get_cache().invalidate_prefix("catalog:")
    get_cache().invalidate_prefix("intake:categories:")


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> list[CategoryOut]:
    """Return category_master policy records (cached 5 min, invalidated on admin writes)."""
    db_scope = str(db.get_bind().url) if db.get_bind() is not None else "default"
    cache_key = f"catalog:categories:{db_scope}:{include_inactive}"

    def _load() -> list[dict]:
        stmt = select(CategoryMaster).order_by(CategoryMaster.category_id)
        if not include_inactive:
            stmt = stmt.where(CategoryMaster.is_active.is_(True))
        rows = db.scalars(stmt).all()
        return [CategoryOut.model_validate(r).model_dump(mode="json") for r in rows]

    cached = get_cache().get_or_compute(cache_key, ttl_seconds=_CATALOG_TTL, compute=_load)
    return [CategoryOut.model_validate(r) for r in cached]


@router.post("/categories", response_model=CategoryOut, status_code=201)
def create_category(
    payload: CategoryCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> CategoryOut:
    """Register a new grievance category dynamically without restart (admin-only)."""
    require_admin(actor)
    cid = payload.category_id.strip().upper()
    if db.get(CategoryMaster, cid) is not None:
        raise HTTPException(status_code=409, detail=f"Category '{cid}' already exists.")
    dept = db.get(DepartmentDirectory, payload.responsible_department_id.strip().upper())
    if dept is None or not dept.is_active:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Department '{payload.responsible_department_id}' "
                "does not exist or is inactive."
            ),
        )
    prio = payload.default_priority.strip().upper()
    if prio not in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}:
        raise HTTPException(
            status_code=400,
            detail="default_priority must be LOW/MEDIUM/HIGH/CRITICAL.",
        )
    auto_ok = (
        False
        if (payload.sensitive or payload.identity_hiding)
        else bool(payload.auto_resolution_allowed)
    )
    row = CategoryMaster(
        category_id=cid,
        category=payload.category.strip(),
        subcategory=payload.subcategory.strip(),
        responsible_department_id=dept.department_id,
        responsible_department=dept.department_name,
        default_assignee=(
            payload.default_assignee or f"{dept.department_name} - Duty Officer"
        ).strip(),
        sla_days=payload.sla_days,
        sensitive=payload.sensitive,
        identity_hiding=payload.identity_hiding,
        default_priority=prio,
        auto_resolution_allowed=auto_ok,
        is_active=True,
        policy_note=payload.policy_note.strip(),
    )
    db.add(row)
    db.flush()
    existing_cap = db.scalars(
        select(DepartmentCapability).where(
            DepartmentCapability.department_id == dept.department_id,
            DepartmentCapability.category_id == cid,
        )
    ).first()
    if existing_cap is None:
        db.add(
            DepartmentCapability(
                id=f"CAP-{uuid4().hex[:10].upper()}",
                department_id=dept.department_id,
                category_id=cid,
                role_type="PRIMARY",
                is_active=True,
                notes="Auto-linked primary responsibility on category creation.",
            )
        )
    db.commit()
    db.refresh(row)
    _invalidate_catalog_cache()
    return CategoryOut.model_validate(row)


@router.patch("/categories/{category_id}", response_model=CategoryOut)
def update_category(
    category_id: str,
    payload: CategoryUpdateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> CategoryOut:
    """Update a category's policy, SLA, responsible department, or active status (admin-only)."""
    require_admin(actor)
    row = db.get(CategoryMaster, category_id.strip().upper())
    if row is None:
        raise HTTPException(status_code=404, detail=f"Category '{category_id}' not found.")
    if payload.responsible_department_id is not None:
        dept = db.get(DepartmentDirectory, payload.responsible_department_id.strip().upper())
        if dept is None or not dept.is_active:
            raise HTTPException(
                status_code=400, detail="Responsible department invalid or inactive."
            )
        row.responsible_department_id = dept.department_id
        row.responsible_department = dept.department_name
    if payload.category is not None:
        row.category = payload.category.strip()
    if payload.subcategory is not None:
        row.subcategory = payload.subcategory.strip()
    if payload.default_assignee is not None:
        row.default_assignee = payload.default_assignee.strip()
    if payload.sla_days is not None:
        row.sla_days = payload.sla_days
    if payload.sensitive is not None:
        row.sensitive = payload.sensitive
    if payload.identity_hiding is not None:
        row.identity_hiding = payload.identity_hiding
    if payload.default_priority is not None:
        prio = payload.default_priority.strip().upper()
        if prio not in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}:
            raise HTTPException(status_code=400, detail="Invalid default_priority.")
        row.default_priority = prio
    if payload.auto_resolution_allowed is not None:
        row.auto_resolution_allowed = payload.auto_resolution_allowed
    if row.sensitive or row.identity_hiding:
        row.auto_resolution_allowed = False
    if payload.is_active is not None:
        row.is_active = payload.is_active
    if payload.policy_note is not None:
        row.policy_note = payload.policy_note.strip()
    db.commit()
    db.refresh(row)
    _invalidate_catalog_cache()
    return CategoryOut.model_validate(row)


@router.get("/departments", response_model=list[DepartmentOut])
def list_departments(
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> list[DepartmentOut]:
    """Return department_directory routing records (cached 5 min, invalidated on admin writes)."""
    db_scope = str(db.get_bind().url) if db.get_bind() is not None else "default"
    cache_key = f"catalog:departments:{db_scope}:{include_inactive}"

    def _load() -> list[dict]:
        stmt = select(DepartmentDirectory).order_by(DepartmentDirectory.department_id)
        if not include_inactive:
            stmt = stmt.where(DepartmentDirectory.is_active.is_(True))
        rows = db.scalars(stmt).all()
        return [DepartmentOut.model_validate(r).model_dump(mode="json") for r in rows]

    cached = get_cache().get_or_compute(cache_key, ttl_seconds=_CATALOG_TTL, compute=_load)
    return [DepartmentOut.model_validate(r) for r in cached]


@router.post("/departments", response_model=DepartmentOut, status_code=201)
def create_department(
    payload: DepartmentCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> DepartmentOut:
    """Register a new municipal department dynamically without code changes (admin-only)."""
    require_admin(actor)
    did = payload.department_id.strip().upper()
    if db.get(DepartmentDirectory, did) is not None:
        raise HTTPException(status_code=409, detail=f"Department '{did}' already exists.")
    row = DepartmentDirectory(
        department_id=did,
        department_name=payload.department_name.strip(),
        service_scope=payload.service_scope.strip(),
        jurisdiction_type=payload.jurisdiction_type.strip(),
        jurisdiction_mapping=payload.jurisdiction_mapping.strip(),
        contact_email_demo=payload.contact_email_demo.strip(),
        contact_channel=payload.contact_channel.strip(),
        mock_webhook_id=(payload.mock_webhook_id or f"MOCK-WH-{did}").strip(),
        is_real_contact=False,
        is_active=True,
        notes=payload.notes.strip(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    _invalidate_catalog_cache()
    return DepartmentOut.model_validate(row)


@router.patch("/departments/{department_id}", response_model=DepartmentOut)
def update_department(
    department_id: str,
    payload: DepartmentUpdateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> DepartmentOut:
    """Update department details or active status (admin-only)."""
    require_admin(actor)
    row = db.get(DepartmentDirectory, department_id.strip().upper())
    if row is None:
        raise HTTPException(status_code=404, detail=f"Department '{department_id}' not found.")
    if payload.department_name is not None:
        row.department_name = payload.department_name.strip()
    if payload.service_scope is not None:
        row.service_scope = payload.service_scope.strip()
    if payload.jurisdiction_type is not None:
        row.jurisdiction_type = payload.jurisdiction_type.strip()
    if payload.jurisdiction_mapping is not None:
        row.jurisdiction_mapping = payload.jurisdiction_mapping.strip()
    if payload.is_active is not None:
        row.is_active = payload.is_active
    if payload.notes is not None:
        row.notes = payload.notes.strip()
    db.commit()
    db.refresh(row)
    _invalidate_catalog_cache()
    return DepartmentOut.model_validate(row)


@router.get("/department-capabilities")
def list_department_capabilities(
    category_id: str | None = Query(default=None),
    department_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """List configured primary/supporting department responsibility mappings."""
    stmt = select(DepartmentCapability).where(DepartmentCapability.is_active.is_(True))
    if category_id:
        stmt = stmt.where(DepartmentCapability.category_id == category_id.strip().upper())
    if department_id:
        stmt = stmt.where(DepartmentCapability.department_id == department_id.strip().upper())
    rows = db.scalars(stmt.order_by(DepartmentCapability.category_id)).all()
    return [
        {
            "id": r.id,
            "department_id": r.department_id,
            "category_id": r.category_id,
            "role_type": r.role_type,
            "is_active": r.is_active,
            "notes": r.notes,
        }
        for r in rows
    ]


@router.post("/department-capabilities", status_code=201)
def create_department_capability(
    payload: CapabilityCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    """Authorize a department as PRIMARY or SUPPORTING for a category (admin-only)."""
    require_admin(actor)
    did = payload.department_id.strip().upper()
    cid = payload.category_id.strip().upper()
    role_type = payload.role_type.strip().upper()
    if role_type not in {"PRIMARY", "SUPPORTING"}:
        raise HTTPException(status_code=400, detail="role_type must be PRIMARY or SUPPORTING.")
    if db.get(DepartmentDirectory, did) is None:
        raise HTTPException(status_code=404, detail=f"Department '{did}' not found.")
    if db.get(CategoryMaster, cid) is None:
        raise HTTPException(status_code=404, detail=f"Category '{cid}' not found.")
    existing = db.scalars(
        select(DepartmentCapability).where(
            DepartmentCapability.department_id == did,
            DepartmentCapability.category_id == cid,
        )
    ).first()
    if existing is not None:
        existing.role_type = role_type
        existing.is_active = True
        existing.notes = payload.notes.strip()
        row = existing
    else:
        row = DepartmentCapability(
            id=f"CAP-{uuid4().hex[:10].upper()}",
            department_id=did,
            category_id=cid,
            role_type=role_type,
            is_active=True,
            notes=payload.notes.strip(),
        )
        db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "id": row.id,
        "department_id": row.department_id,
        "category_id": row.category_id,
        "role_type": row.role_type,
        "is_active": row.is_active,
        "notes": row.notes,
    }


@router.get("/grievances/history", response_model=list[HistoricalGrievanceOut])
def list_historical_grievances(
    q: str | None = Query(default=None, description="Keyword search across complaint/locality"),
    category_id: str | None = Query(default=None),
    taluka: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[HistoricalGrievanceOut]:
    """Search all synthetic historical cases (sensitive text masked for public safety)."""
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
    stmt = stmt.order_by(GrievanceHistory.submission_date.desc()).offset(offset).limit(limit)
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
