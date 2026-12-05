"""Grievance read, search, assignment, status update, duplicate, SLA, and audit endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.routes.audit import audit_events_to_out
from backend.app.config import get_settings
from backend.app.db.models import (
    AuditLog,
    DepartmentDirectory,
    Grievance,
    GrievanceDuplicate,
    ReviewQueueItem,
    SlaPrediction,
)
from backend.app.db.session import get_db
from backend.app.schemas.audit import AuditEventOut
from backend.app.schemas.grievance import (
    DuplicateMatchOut,
    GrievanceAssignRequest,
    GrievanceOut,
    GrievanceStatusUpdateRequest,
    SlaPredictionOut,
)
from backend.app.security.auth import (
    ActorContext,
    can_view_sensitive,
    get_actor_context,
    require_officer,
)
from backend.app.services.audit import append_audit_event
from backend.app.services.cache import get_cache
from backend.app.services.grievance_lifecycle import (
    ALLOWED_STATUS_VALUES,
    find_pending_review_item,
)
from backend.app.services.grievance_presenter import (
    build_grievance_out,
    build_grievance_out_batch,
)
from backend.app.services.rag import retrieve_supporting_cases
from backend.app.services.sla import compute_category_sla

router = APIRouter(prefix="/api/grievances", tags=["grievances"])


@router.get("", response_model=list[GrievanceOut])
def list_grievances(
    category_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    taluka: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> list[GrievanceOut]:
    """List submitted grievances; sensitive complaints are redacted for public/citizen viewers."""
    stmt = select(Grievance)
    if category_id:
        stmt = stmt.where(Grievance.category_id == category_id)
    if status:
        stmt = stmt.where(Grievance.status == status)
    if taluka:
        stmt = stmt.where(Grievance.taluka.ilike(f"%{taluka}%"))
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            Grievance.grievance_id.ilike(pattern)
            | Grievance.subcategory.ilike(pattern)
            | Grievance.department_assigned.ilike(pattern)
        )
    stmt = stmt.order_by(Grievance.created_at.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    viewer_role = (
        "officer" if can_view_sensitive(actor, citizen_id=None) else actor.role
    )
    return build_grievance_out_batch(db, rows, viewer_role=viewer_role)


@router.get("/{grievance_id}", response_model=GrievanceOut)
def get_grievance_detail(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> GrievanceOut:
    """Fetch a single grievance with role-based redaction and supporting RAG evidence."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")

    is_protected = row.sensitive or row.identity_hiding
    privileged = can_view_sensitive(actor, citizen_id=row.citizen_id)
    viewer_role = "officer" if privileged else actor.role
    if is_protected and not privileged:
        evidence: list[dict[str, object]] = []
    else:
        evidence = retrieve_supporting_cases(
            db,
            query_text=(
                f"{row.subcategory or ''} {row.taluka or ''}"
                if is_protected
                else (row.description or row.original_text)
            ),
            category_id=row.category_id,
            taluka=None if is_protected else row.taluka,
            locality=None if is_protected else row.locality,
            top_k=5,
            exclude_grievance_id=row.grievance_id,
            settings=get_settings(),
        )
    return build_grievance_out(
        db,
        row,
        viewer_role=viewer_role,
        retrieved_cases=evidence,
    )


@router.patch("/{grievance_id}/assign", response_model=GrievanceOut)
def assign_grievance_department(
    grievance_id: str,
    payload: GrievanceAssignRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> GrievanceOut:
    """Assign or re-route a grievance to a valid database department (officer-only)."""
    require_officer(actor)
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")

    dept = db.get(DepartmentDirectory, payload.department_id)
    if dept is None:
        raise HTTPException(
            status_code=400,
            detail=f"Department {payload.department_id} does not exist in department_directory.",
        )

    row.department_id = dept.department_id
    row.department_assigned = dept.department_name
    summary = (
        f"Officer assigned department {dept.department_id} ({dept.department_name})"
        + (f" — {payload.note.strip()}" if payload.note else "")
    )
    append_audit_event(
        db,
        grievance=row,
        grievance_id=row.grievance_id,
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action="OFFICER_ASSIGN_DEPARTMENT",
        output_summary=summary,
        confidence=row.confidence,
        policy_result=row.policy_decision,
        tool_name="assign_department",
        tool_result=f"ASSIGNED:{dept.department_id}",
    )
    db.commit()
    get_cache().invalidate_prefix("hotspots:")
    db.refresh(row)
    return build_grievance_out(db, row, viewer_role=actor.role)


@router.patch("/{grievance_id}/status", response_model=GrievanceOut)
def update_grievance_status(
    grievance_id: str,
    payload: GrievanceStatusUpdateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> GrievanceOut:
    """Update grievance status (citizen dispute escalation or officer transition)."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")

    role = actor.role
    requested_status = payload.status.strip().upper()

    if requested_status not in ALLOWED_STATUS_VALUES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported status '{requested_status}'.",
        )

    # Citizen dispute path: always routes to human review; never auto-closes
    if payload.disputed is True:
        can_dispute = (
            role in {"officer", "admin", "citizen_owner", "owner"}
            or actor.user_id == row.citizen_id
            or (actor.auth_mode == "demo_header" and actor.user_id == "demo-user")
        )
        if not can_dispute:
            raise HTTPException(
                status_code=403,
                detail="Only the owning citizen or an officer may dispute this grievance.",
            )

        row.disputed = True
        row.human_review_required = True
        row.policy_decision = "HUMAN_REVIEW_REQUIRED"
        row.policy_reason = (
            f"{row.policy_reason} Citizen marked case as disputed; mandatory human review queued."
        ).strip()
        row.status = "HUMAN_REVIEW_REQUIRED"

        existing_rev = db.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.grievance_id == row.grievance_id)
        ).one_or_none()
        if existing_rev is None:
            db.add(
                ReviewQueueItem(
                    id=f"REV-{uuid4().hex[:12].upper()}",
                    grievance_id=row.grievance_id,
                    reason="Citizen disputed classification or routing decision.",
                    priority="HIGH",
                    sensitive=row.sensitive,
                    identity_hiding=row.identity_hiding,
                    confidence=row.confidence,
                    confidence_level=row.confidence_level,
                    review_status="PENDING",
                )
            )
        else:
            existing_rev.review_status = "PENDING"
            existing_rev.reason = "Citizen disputed classification or routing decision."

        append_audit_event(
            db,
            grievance=row,
            grievance_id=row.grievance_id,
            actor_type="CITIZEN",
            actor_name=actor.user_id,
            action="CITIZEN_DISPUTE_ESCALATION",
            output_summary=(
                f"Citizen disputed grievance decision ({payload.note.strip() or 'no note'}). "
                "Routed to mandatory human review."
            ),
            confidence=row.confidence,
            policy_result="HUMAN_REVIEW_REQUIRED",
        )
        db.commit()
        get_cache().invalidate_prefix("hotspots:")
        db.refresh(row)
        return build_grievance_out(db, row, viewer_role=role)

    # All non-dispute lifecycle transitions require an authorised officer
    require_officer(actor)
    if requested_status in {"RESOLVED", "CLOSED"}:
        if not (payload.note.strip() or (payload.review_decision or "").strip()):
            raise HTTPException(
                status_code=400,
                detail="Closing or resolving a grievance requires a concise officer audit note.",
            )
        if row.sensitive or row.human_review_required:
            pending_review = find_pending_review_item(db, row.grievance_id)
            if pending_review is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Cannot transition grievance {row.grievance_id} to {requested_status} "
                        f"while human review item {pending_review.id} is PENDING; "
                        f"resolve via POST /api/review-queue/{pending_review.id}/action."
                    ),
                )

    row.status = requested_status
    if payload.disputed is not None:
        row.disputed = payload.disputed
    note_summary = payload.review_decision or payload.note or f"Status set to {requested_status}"
    append_audit_event(
        db,
        grievance=row,
        grievance_id=row.grievance_id,
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action="OFFICER_STATUS_UPDATE",
        output_summary=f"Officer transitioned status to {requested_status}: {note_summary}",
        confidence=row.confidence,
        policy_result=row.policy_decision,
    )
    db.commit()
    get_cache().invalidate_prefix("hotspots:")
    db.refresh(row)
    return build_grievance_out(db, row, viewer_role=role)


@router.get("/{grievance_id}/duplicates", response_model=list[DuplicateMatchOut])
def get_grievance_duplicates(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> list[DuplicateMatchOut]:
    """Return preserved duplicate / related-case links without merging."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")
    if (row.sensitive or row.identity_hiding) and not can_view_sensitive(
        actor, citizen_id=row.citizen_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Duplicate records for protected grievances are restricted to officers.",
        )

    dups = db.scalars(
        select(GrievanceDuplicate)
        .where(GrievanceDuplicate.new_grievance_id == grievance_id)
        .order_by(GrievanceDuplicate.duplicate_score.desc())
    ).all()
    return [
        DuplicateMatchOut(
            id=d.id,
            new_grievance_id=d.new_grievance_id,
            related_grievance_id=d.related_grievance_id,
            related_source_type=d.related_source_type,
            related_status=getattr(d, "related_status", None),
            duplicate_score=d.duplicate_score,
            text_similarity=d.text_similarity,
            location_similarity=d.location_similarity,
            time_proximity=d.time_proximity,
            alert_level=d.alert_level,
            review_status=d.review_status,
            note=d.note,
        )
        for d in dups
    ]


@router.get("/{grievance_id}/sla", response_model=SlaPredictionOut)
def get_grievance_sla(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> SlaPredictionOut:
    """Return SLA prediction for a grievance (explicitly marked as recommendation)."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")
    hide_cat = (row.sensitive or row.identity_hiding) and not can_view_sensitive(
        actor, citizen_id=row.citizen_id
    )

    sla_row = db.scalars(
        select(SlaPrediction)
        .where(SlaPrediction.grievance_id == grievance_id)
        .order_by(SlaPrediction.computed_at.desc())
    ).first()
    if sla_row is not None:
        return SlaPredictionOut(
            grievance_id=sla_row.grievance_id,
            category_id=None if hide_cat else sla_row.category_id,
            sla_days=sla_row.sla_days,
            submission_date=sla_row.submission_date,
            due_date=sla_row.due_date,
            remaining_days=sla_row.remaining_days,
            sla_risk=sla_row.sla_risk,
            is_recommendation=sla_row.is_recommendation,
            disclaimer=sla_row.disclaimer,
        )

    sub_dt = row.submission_date or datetime.now(UTC)
    computed = compute_category_sla(
        db,
        category_id=row.category_id,
        submission_date=sub_dt,
        fallback_sla_days=int(row.sla_days or 5),
    )
    return SlaPredictionOut(
        grievance_id=row.grievance_id,
        category_id=None if hide_cat else row.category_id,
        sla_days=computed["sla_days"],
        submission_date=sub_dt,
        due_date=computed["due_date"],
        remaining_days=computed["remaining_days"],
        sla_risk=computed["sla_risk"],
    )


@router.get("/{grievance_id}/audit", response_model=list[AuditEventOut])
def get_grievance_audit_events(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> list[AuditEventOut]:
    """Return chronological audit trail (concise redacted summaries; zero chain-of-thought)."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")

    events = db.scalars(
        select(AuditLog)
        .where(AuditLog.grievance_id == grievance_id)
        .order_by(AuditLog.timestamp.asc())
    ).all()
    return audit_events_to_out(db, events, actor)
