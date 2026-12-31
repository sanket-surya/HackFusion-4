"""Grievance read, search, assignment, status update, duplicate, SLA, and audit endpoints."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.routes.audit import audit_events_to_out
from backend.app.config import get_settings
from backend.app.db.models import (
    AuditLog,
    DepartmentCapability,
    DepartmentDirectory,
    Grievance,
    GrievanceAssignment,
    GrievanceDuplicate,
    ReviewQueueItem,
    SlaPrediction,
)
from backend.app.db.session import get_actor_db
from backend.app.schemas.audit import AuditEventOut
from backend.app.schemas.grievance import (
    AttachmentOut,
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
from backend.app.services.attachments import (
    list_grievance_attachments,
    load_attachment_content,
    store_grievance_attachment,
)
from backend.app.services.audit import append_audit_event
from backend.app.services.cache import get_cache
from backend.app.services.email_notifications import notify_grievance_event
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
    db: Session = Depends(get_actor_db),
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
    db: Session = Depends(get_actor_db),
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
    db: Session = Depends(get_actor_db),
) -> GrievanceOut:
    """Assign or re-route a grievance to a valid database department (officer-only)."""
    require_officer(actor)
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")

    dept = db.get(DepartmentDirectory, payload.department_id)
    if dept is None or not dept.is_active:
        raise HTTPException(
            status_code=400,
            detail=f"Department {payload.department_id} does not exist or is inactive.",
        )

    # Mark prior PRIMARY assignment history inactive and append new audit-tracked record
    prior_primary = db.scalars(
        select(GrievanceAssignment).where(
            GrievanceAssignment.grievance_id == row.grievance_id,
            GrievanceAssignment.assignment_role == "PRIMARY",
            GrievanceAssignment.is_active.is_(True),
        )
    ).all()
    for prev in prior_primary:
        prev.is_active = False

    db.add(
        GrievanceAssignment(
            id=f"ASG-{uuid4().hex[:10].upper()}",
            grievance_id=row.grievance_id,
            department_id=dept.department_id,
            assignment_role="PRIMARY",
            assigned_by=actor.user_id,
            reason=(payload.note or "Officer primary department assignment").strip(),
            is_active=True,
        )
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
    try:
        notify_grievance_event(
            grievance_id=row.grievance_id,
            citizen_event="DEPARTMENT_ASSIGNED",
            officer_event="OFFICER_REASSIGNED",
            event_version=f"assign:{dept.department_id}:{uuid4().hex[:6]}",
            settings=get_settings(),
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Email hook skipped: %s", exc)
    return build_grievance_out(db, row, viewer_role=actor.role)


@router.get("/{grievance_id}/assignments")
def list_grievance_assignments(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[dict[str, object]]:
    """List primary and supporting department assignment history for a grievance."""
    require_officer(actor, allow_basic=True)
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")
    items = db.scalars(
        select(GrievanceAssignment)
        .where(GrievanceAssignment.grievance_id == grievance_id)
        .order_by(GrievanceAssignment.created_at.desc())
    ).all()
    return [
        {
            "id": it.id,
            "grievance_id": it.grievance_id,
            "department_id": it.department_id,
            "assignment_role": it.assignment_role,
            "assigned_by": it.assigned_by,
            "reason": it.reason,
            "is_active": it.is_active,
            "created_at": it.created_at,
        }
        for it in items
    ]


@router.post("/{grievance_id}/supporting-departments", status_code=201)
def add_supporting_department(
    grievance_id: str,
    payload: GrievanceAssignRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, object]:
    """Attach an authorized supporting department using DB capability rules (officer-only)."""
    require_officer(actor)
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")
    did = payload.department_id.strip().upper()
    dept = db.get(DepartmentDirectory, did)
    if dept is None or not dept.is_active:
        raise HTTPException(
            status_code=400,
            detail=f"Department {did} does not exist or is inactive.",
        )
    if row.category_id:
        caps = db.scalars(
            select(DepartmentCapability).where(
                DepartmentCapability.category_id == row.category_id,
                DepartmentCapability.is_active.is_(True),
            )
        ).all()
        if caps and not any(c.department_id == did for c in caps):
            raise HTTPException(
                status_code=403,
                detail=(
                    f"Department {did} is not authorized in department_capabilities "
                    f"for category {row.category_id}."
                ),
            )
    asg = GrievanceAssignment(
        id=f"ASG-{uuid4().hex[:10].upper()}",
        grievance_id=row.grievance_id,
        department_id=did,
        assignment_role="SUPPORTING",
        assigned_by=actor.user_id,
        reason=(payload.note or "Added supporting department for coordination").strip(),
        is_active=True,
    )
    db.add(asg)
    append_audit_event(
        db,
        grievance=row,
        grievance_id=row.grievance_id,
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action="SUPPORTING_DEPARTMENT_ASSIGNED",
        output_summary=(
            f"Added supporting department {did} ({dept.department_name})"
            + (f" — {payload.note.strip()}" if payload.note else "")
        ),
        confidence=row.confidence,
        policy_result=row.policy_decision,
        tool_name="assign_supporting_department",
        tool_result=f"SUPPORTING:{did}",
    )
    db.commit()
    db.refresh(asg)
    return {
        "id": asg.id,
        "grievance_id": asg.grievance_id,
        "department_id": asg.department_id,
        "assignment_role": asg.assignment_role,
        "assigned_by": asg.assigned_by,
        "reason": asg.reason,
        "is_active": asg.is_active,
        "created_at": asg.created_at,
    }


@router.patch("/{grievance_id}/status", response_model=GrievanceOut)
def update_grievance_status(
    grievance_id: str,
    payload: GrievanceStatusUpdateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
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
        row.status = "HUMAN_REVIEW_REQUIRED"
        existing_review = db.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.grievance_id == row.grievance_id)
        ).first()
        dispute_reason = (
            "Citizen disputed grievance: "
            f"{payload.note.strip() or 'Review requested'}"
        )
        if existing_review is None:
            db.add(
                ReviewQueueItem(
                    id=f"REV-{uuid4().hex[:12].upper()}",
                    grievance_id=row.grievance_id,
                    reason=dispute_reason,
                    priority="HIGH",
                    sensitive=row.sensitive,
                    identity_hiding=row.identity_hiding,
                    confidence=row.confidence,
                    confidence_level=row.confidence_level,
                    review_status="PENDING",
                )
            )
        else:
            existing_review.review_status = "PENDING"
            existing_review.priority = "HIGH"
            existing_review.reason = dispute_reason
            existing_review.decision_summary = None
            existing_review.reviewed_by = None
            existing_review.reviewed_at = None
        append_audit_event(
            db,
            grievance=row,
            grievance_id=row.grievance_id,
            actor_type="CITIZEN",
            actor_name=actor.user_id,
            action="CITIZEN_DISPUTE_ESCALATED",
            output_summary=(
                "Citizen disputed outcome; escalated to senior officer review. "
                + (payload.note.strip() or "No note provided.")
            ),
            confidence=row.confidence,
            policy_result="ESCALATED_HUMAN_REVIEW",
        )
        db.commit()
        get_cache().invalidate_prefix("hotspots:")
        db.refresh(row)
        try:
            notify_grievance_event(
                grievance_id=row.grievance_id,
                citizen_event="DISPUTE_SUBMITTED",
                officer_event="ESCALATION_ALERT",
                admin_event="ADMIN_CRITICAL_ESCALATION",
                event_version=f"dispute:{uuid4().hex[:6]}",
                settings=get_settings(),
            )
        except Exception as exc:
            logging.getLogger(__name__).warning("Dispute email hook skipped: %s", exc)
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
    try:
        c_ev = (
            "GRIEVANCE_RESOLVED"
            if requested_status in {"RESOLVED", "CLOSED"}
            else "GRIEVANCE_REOPENED"
            if requested_status == "REOPENED_ESCALATED"
            else "STATUS_CHANGED"
        )
        a_ev = (
            "ADMIN_CRITICAL_ESCALATION"
            if "ESCALATED" in requested_status
            else None
        )
        notify_grievance_event(
            grievance_id=row.grievance_id,
            citizen_event=c_ev,
            admin_event=a_ev,
            event_version=f"status:{requested_status}:{uuid4().hex[:6]}",
            settings=get_settings(),
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Email hook skipped: %s", exc)
    return build_grievance_out(db, row, viewer_role=role)


@router.get("/{grievance_id}/duplicates", response_model=list[DuplicateMatchOut])
def get_grievance_duplicates(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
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
    db: Session = Depends(get_actor_db),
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
    db: Session = Depends(get_actor_db),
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


@router.get("/{grievance_id}/attachments", response_model=list[AttachmentOut])
def get_grievance_attachments(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[AttachmentOut]:
    """List evidence attachments for a grievance (redacted on protected records)."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")
    return list_grievance_attachments(db, grievance=row, actor=actor, settings=get_settings())


@router.post("/{grievance_id}/attachments", response_model=AttachmentOut, status_code=201)
async def upload_grievance_attachment(
    grievance_id: str,
    file: UploadFile = File(...),
    evidence_role: str = Query(default="citizen"),
    captured_at: str | None = Query(default=None),
    gps_lat: float | None = Query(default=None),
    gps_lon: float | None = Query(default=None),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> AttachmentOut:
    """Validate and persist a multipart evidence file linked to a grievance."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")
    return await store_grievance_attachment(
        db,
        grievance=row,
        upload=file,
        actor=actor,
        settings=get_settings(),
        evidence_role=evidence_role,
        captured_at=captured_at,
        gps_lat=gps_lat,
        gps_lon=gps_lon,
    )


@router.get("/{grievance_id}/attachments/{attachment_id}")
def download_grievance_attachment(
    grievance_id: str,
    attachment_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> Response:
    """Download stored evidence bytes cleanly with Content-Disposition: attachment."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")
    payload, mime_type, filename = load_attachment_content(
        db,
        grievance=row,
        attachment_id=attachment_id,
        actor=actor,
        settings=get_settings(),
    )
    ascii_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", filename).strip("._") or "evidence.bin"
    return Response(
        content=payload,
        media_type=mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{ascii_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
