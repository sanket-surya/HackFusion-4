"""Unified grievance lifecycle state machine and officer review transitions."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import (
    CategoryMaster,
    DepartmentDirectory,
    Grievance,
    ReviewQueueItem,
    SlaPrediction,
)
from backend.app.schemas.review import ReviewActionRequest
from backend.app.security.auth import ActorContext
from backend.app.services.audit import append_audit_event
from backend.app.services.cache import get_cache
from backend.app.services.sla import compute_category_sla
from backend.app.services.work_orders import issue_simulated_work_order

ALLOWED_STATUS_VALUES = {
    "DRAFT",
    "AWAITING_CONFIRMATION",
    "CONFIRMED",
    "HUMAN_REVIEW_REQUIRED",
    "SIMULATED_WORK_ORDER_CREATED",
    "ROUTED_OFFICER_REVIEW_RECOMMENDED",
    "IN_PROGRESS",
    "CLARIFICATION_REQUESTED",
    "REOPENED_ESCALATED",
    "ESCALATED_TO_SUPERVISOR",
    "ESCALATED_TO_SENIOR_OFFICER",
    "HUMAN_INTERVENTION_REQUIRED",
    "OFFICER_APPROVED",
    "OFFICER_OVERRIDDEN",
    "RESOLVED",
    "CLOSED",
}

VALID_REVIEW_ACTIONS = {"APPROVE", "OVERRIDE", "REQUEST_INFO", "ESCALATE"}


class ReviewConflictError(ValueError):
    """Raised when attempting an officer review action on an already-processed item."""

_ACTION_TO_REVIEW_STATUS = {
    "APPROVE": "APPROVED",
    "OVERRIDE": "OVERRIDDEN",
    "REQUEST_INFO": "INFO_REQUESTED",
    "ESCALATE": "ESCALATED",
}

_ACTION_TO_GRIEVANCE_STATUS = {
    "APPROVE": "OFFICER_APPROVED",
    "OVERRIDE": "OFFICER_OVERRIDDEN",
    "REQUEST_INFO": "CLARIFICATION_REQUESTED",
    "ESCALATE": "ESCALATED_TO_SENIOR_OFFICER",
}


def find_pending_review_item(
    session: Session, grievance_id: str
) -> ReviewQueueItem | None:
    """Return the active PENDING review queue item for a grievance, if any."""
    return session.scalars(
        select(ReviewQueueItem).where(
            ReviewQueueItem.grievance_id == grievance_id,
            ReviewQueueItem.review_status == "PENDING",
        )
    ).first()


def act_on_review_item(
    session: Session,
    *,
    item_id: str,
    payload: ReviewActionRequest,
    actor: ActorContext,
) -> tuple[ReviewQueueItem, Grievance]:
    """Validate and apply an officer review-queue action atomically."""
    action = payload.action.strip().upper()
    if action not in VALID_REVIEW_ACTIONS:
        raise ValueError(
            f"Invalid review action '{action}'. Must be one of {sorted(VALID_REVIEW_ACTIONS)}."
        )
    if not payload.decision_summary.strip():
        raise ValueError("A concise decision_summary is required for officer review actions.")

    if payload.new_status is not None and payload.new_status.strip():
        next_status = payload.new_status.strip().upper()
        if next_status not in ALLOWED_STATUS_VALUES:
            raise ValueError(
                f"Unsupported status '{next_status}'. "
                f"Must be one of {sorted(ALLOWED_STATUS_VALUES)}."
            )
    else:
        next_status = _ACTION_TO_GRIEVANCE_STATUS[action]

    item = session.get(ReviewQueueItem, item_id)
    if item is None:
        raise LookupError(f"Review queue item {item_id} not found.")
    if item.review_status != "PENDING":
        raise ReviewConflictError(
            f"Review queue item {item_id} is already {item.review_status} "
            "and cannot be acted on again."
        )
    grievance = session.get(Grievance, item.grievance_id)
    if grievance is None:
        raise LookupError(f"Grievance {item.grievance_id} not found.")

    if payload.department_id:
        dept = session.get(DepartmentDirectory, payload.department_id)
        if dept is None:
            raise ValueError(f"Department {payload.department_id} does not exist.")
        grievance.department_id = dept.department_id
        grievance.department_assigned = dept.department_name

    item.review_status = _ACTION_TO_REVIEW_STATUS[action]
    item.decision_summary = payload.decision_summary.strip()[:500]
    item.reviewed_by = actor.user_id
    item.reviewed_at = datetime.now(UTC)

    grievance.status = next_status
    if action == "OVERRIDE" and next_status != "HUMAN_REVIEW_REQUIRED":
        grievance.human_review_required = False

    append_audit_event(
        session,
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
            session.get(CategoryMaster, grievance.category_id)
            if grievance.category_id
            else None
        )
        dept_id = grievance.department_id or (cat.responsible_department_id if cat else None)
        if dept_id:
            dept = session.get(DepartmentDirectory, dept_id)
            grievance.department_id = dept_id
            if dept and not grievance.department_assigned:
                grievance.department_assigned = dept.department_name
            issue_simulated_work_order(
                session,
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
            existing_sla = session.scalars(
                select(SlaPrediction).where(
                    SlaPrediction.grievance_id == grievance.grievance_id
                )
            ).first()
            if existing_sla is None and grievance.category_id:
                sla_info = compute_category_sla(
                    session,
                    category_id=grievance.category_id,
                    submission_date=datetime.now(UTC),
                    fallback_sla_days=int(grievance.sla_days or 5),
                )
                grievance.sla_days = sla_info["sla_days"]
                grievance.due_date = sla_info["due_date"]
                grievance.sla_risk = sla_info["sla_risk"]
                session.add(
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

    session.commit()
    get_cache().invalidate_prefix("hotspots:")
    session.refresh(item)
    session.refresh(grievance)
    return item, grievance
