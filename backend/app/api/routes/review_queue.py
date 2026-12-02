"""Officer-only human-review queue endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import (
    CategoryMaster,
    DepartmentDirectory,
    Grievance,
    ReviewQueueItem,
    SlaPrediction,
)
from backend.app.db.session import get_db
from backend.app.schemas.review import ReviewActionRequest, ReviewQueueItemOut
from backend.app.security.auth import ActorContext, get_actor_context, require_officer
from backend.app.services.audit import append_audit_event
from backend.app.services.cache import get_cache
from backend.app.services.redaction import REDACTED_TEXT
from backend.app.services.sla import compute_category_sla
from backend.app.services.work_orders import issue_simulated_work_order

router = APIRouter(prefix="/api/review-queue", tags=["review-queue"])

VALID_REVIEW_ACTIONS = {"APPROVE", "OVERRIDE", "REQUEST_INFO", "ESCALATE"}


def _to_out(
    item: ReviewQueueItem, grievance: Grievance | None, *, mask_sensitive_summary: bool = False
) -> ReviewQueueItemOut:
    summary = grievance.description if grievance else ""
    if mask_sensitive_summary and (item.sensitive or item.identity_hiding):
        summary = REDACTED_TEXT

    return ReviewQueueItemOut(
        id=item.id,
        grievance_id=item.grievance_id,
        reason=item.reason,
        priority=item.priority,
        sensitive=item.sensitive,
        identity_hiding=item.identity_hiding,
        confidence=item.confidence,
        confidence_level=item.confidence_level,
        assigned_officer_id=item.assigned_officer_id,
        review_status=item.review_status,
        decision_summary=item.decision_summary,
        reviewed_by=item.reviewed_by,
        reviewed_at=item.reviewed_at,
        created_at=item.created_at,
        grievance_status=grievance.status if grievance else None,
        category_id=grievance.category_id if grievance else None,
        subcategory=grievance.subcategory if grievance else None,
        department_id=grievance.department_id if grievance else None,
        sentiment=grievance.sentiment if grievance else None,
        affected_scope=grievance.affected_scope if grievance else None,
        redacted_summary=summary,
        policy_reason=grievance.policy_reason if grievance else item.reason,
        sla_risk=grievance.sla_risk if grievance else None,
    )


@router.get("", response_model=list[ReviewQueueItemOut])
def list_review_queue(
    status: str = Query(default="PENDING", description="Filter by review_status or ALL"),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> list[ReviewQueueItemOut]:
    """List human-review queue items (restricted to officers; basic view masks sensitive body)."""
    role = require_officer(
        actor,
        allow_basic=True,
        detail="Review queue is restricted to authorised officers (X-Demo-Role: officer).",
    )
    mask_basic = role == "officer_basic"
    stmt = select(ReviewQueueItem)
    if status.upper() != "ALL":
        stmt = stmt.where(ReviewQueueItem.review_status == status.upper())
    stmt = stmt.order_by(ReviewQueueItem.created_at.desc())
    items = db.scalars(stmt).all()
    grievance_ids = {item.grievance_id for item in items}
    grievances_by_id = (
        {
            g.grievance_id: g
            for g in db.scalars(
                select(Grievance).where(Grievance.grievance_id.in_(grievance_ids))
            ).all()
        }
        if grievance_ids
        else {}
    )
    return [
        _to_out(item, grievances_by_id.get(item.grievance_id), mask_sensitive_summary=mask_basic)
        for item in items
    ]


@router.get("/{item_id}", response_model=ReviewQueueItemOut)
def get_review_queue_item(
    item_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> ReviewQueueItemOut:
    """Fetch a single review queue entry (restricted to authorised officers)."""
    require_officer(
        actor,
        detail="Review queue is restricted to authorised officers (X-Demo-Role: officer).",
    )
    item = db.get(ReviewQueueItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Review queue item {item_id} not found.")
    grievance = db.get(Grievance, item.grievance_id)
    return _to_out(item, grievance)


@router.post("/{item_id}/action", response_model=ReviewQueueItemOut)
def act_on_review_item(
    item_id: str,
    payload: ReviewActionRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> ReviewQueueItemOut:
    """Submit a human officer decision on a review-queue item."""
    require_officer(
        actor,
        detail="Review queue actions require an authorised officer.",
    )
    action = payload.action.strip().upper()
    if action not in VALID_REVIEW_ACTIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid review action '{action}'. "
                f"Must be one of {sorted(VALID_REVIEW_ACTIONS)}."
            ),
        )
    if not payload.decision_summary.strip():
        raise HTTPException(
            status_code=400,
            detail="A concise decision_summary is required for officer review actions.",
        )

    item = db.get(ReviewQueueItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Review queue item {item_id} not found.")
    grievance = db.get(Grievance, item.grievance_id)
    if grievance is None:
        raise HTTPException(status_code=404, detail=f"Grievance {item.grievance_id} not found.")

    if payload.department_id:
        dept = db.get(DepartmentDirectory, payload.department_id)
        if dept is None:
            raise HTTPException(
                status_code=400,
                detail=f"Department {payload.department_id} does not exist.",
            )
        grievance.department_id = dept.department_id
        grievance.department_assigned = dept.department_name

    action_to_review_status = {
        "APPROVE": "APPROVED",
        "OVERRIDE": "OVERRIDDEN",
        "REQUEST_INFO": "INFO_REQUESTED",
        "ESCALATE": "ESCALATED",
    }
    action_to_grievance_status = {
        "APPROVE": "OFFICER_APPROVED",
        "OVERRIDE": "OFFICER_OVERRIDDEN",
        "REQUEST_INFO": "CLARIFICATION_REQUESTED",
        "ESCALATE": "ESCALATED_TO_SENIOR_OFFICER",
    }

    item.review_status = action_to_review_status[action]
    item.decision_summary = payload.decision_summary.strip()[:500]
    item.reviewed_by = actor.user_id
    item.reviewed_at = datetime.now(UTC)

    grievance.status = (
        payload.new_status.strip().upper()
        if payload.new_status
        else action_to_grievance_status[action]
    )

    append_audit_event(
        db,
        grievance=grievance,
        grievance_id=grievance.grievance_id,
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action=f"OFFICER_REVIEW_{action}",
        output_summary=item.decision_summary,
        confidence=grievance.confidence,
        policy_result=grievance.policy_decision,
        tool_name="review_queue_action",
        tool_result=f"{item.review_status}:{grievance.status}",
    )

    if action == "APPROVE":
        cat = (
            db.get(CategoryMaster, grievance.category_id)
            if grievance.category_id
            else None
        )
        dept_id = grievance.department_id or (cat.responsible_department_id if cat else None)
        if dept_id:
            dept = db.get(DepartmentDirectory, dept_id)
            grievance.department_id = dept_id
            if dept and not grievance.department_assigned:
                grievance.department_assigned = dept.department_name
            issue_simulated_work_order(
                db,
                grievance_id=grievance.grievance_id,
                department_id=dept_id,
                subcategory=grievance.subcategory,
                location=grievance.location,
                category=cat,
                actor_type="OFFICER",
                actor_name=actor.user_id,
                created_by=f"OFFICER:{actor.user_id}",
                confidence=grievance.confidence,
                policy_result=grievance.policy_decision,
                grievance=grievance,
                sensitive=grievance.sensitive,
                identity_hiding=grievance.identity_hiding,
            )
            grievance.work_order_created = True
            grievance.human_review_required = False
            existing_sla = db.scalars(
                select(SlaPrediction).where(
                    SlaPrediction.grievance_id == grievance.grievance_id
                )
            ).first()
            if existing_sla is None and grievance.category_id:
                sla_info = compute_category_sla(
                    db,
                    category_id=grievance.category_id,
                    submission_date=datetime.now(UTC),
                    fallback_sla_days=int(grievance.sla_days or 5),
                )
                grievance.sla_days = sla_info["sla_days"]
                grievance.due_date = sla_info["due_date"]
                grievance.sla_risk = sla_info["sla_risk"]
                db.add(
                    SlaPrediction(
                        id=f"SLA-{uuid4().hex[:12].upper()}",
                        grievance_id=grievance.grievance_id,
                        category_id=grievance.category_id,
                        sla_days=int(sla_info["sla_days"]),
                        submission_date=datetime.now(UTC),
                        due_date=sla_info["due_date"],
                        remaining_days=sla_info["remaining_days"],
                        sla_risk=sla_info["sla_risk"],
                        is_recommendation=True,
                    )
                )

    db.commit()
    get_cache().invalidate_prefix("hotspots:")
    db.refresh(item)
    db.refresh(grievance)
    return _to_out(item, grievance)
