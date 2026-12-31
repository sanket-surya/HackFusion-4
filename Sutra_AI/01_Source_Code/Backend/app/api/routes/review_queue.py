"""Officer-only human-review queue endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Grievance, ReviewQueueItem
from backend.app.db.session import get_actor_db
from backend.app.schemas.review import ReviewActionRequest, ReviewQueueItemOut
from backend.app.security.auth import ActorContext, get_actor_context, require_officer
from backend.app.services.email_notifications import notify_grievance_event
from backend.app.services.grievance_lifecycle import (
    VALID_REVIEW_ACTIONS,
    ReviewConflictError,
)
from backend.app.services.grievance_lifecycle import (
    act_on_review_item as apply_review_action,
)
from backend.app.services.redaction import REDACTED_TEXT

router = APIRouter(prefix="/api/review-queue", tags=["review-queue"])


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
    db: Session = Depends(get_actor_db),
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
    db: Session = Depends(get_actor_db),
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
    db: Session = Depends(get_actor_db),
) -> ReviewQueueItemOut:
    """Submit a human officer decision on a review-queue item."""
    require_officer(
        actor,
        detail="Review queue actions require an authorised officer.",
    )
    try:
        item, grievance = apply_review_action(
            db, item_id=item_id, payload=payload, actor=actor
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ReviewConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        action_key = payload.action.strip().upper()
        c_ev = {
            "APPROVE": "DEPARTMENT_ASSIGNED",
            "OVERRIDE": "DEPARTMENT_ASSIGNED",
            "REQUEST_INFO": "INFO_REQUESTED",
            "ESCALATE": "GRIEVANCE_ESCALATED",
        }.get(action_key, "STATUS_CHANGED")
        notify_grievance_event(
            grievance_id=grievance.grievance_id,
            citizen_event=c_ev,
            officer_event="ESCALATION_ALERT" if action_key == "ESCALATE" else None,
            admin_event="ADMIN_CRITICAL_ESCALATION" if action_key == "ESCALATE" else None,
            event_version=f"review:{item.id}:{action_key}",
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Review action email hook skipped: %s", exc)
    return _to_out(item, grievance)


__all__ = ["VALID_REVIEW_ACTIONS", "act_on_review_item", "router"]
