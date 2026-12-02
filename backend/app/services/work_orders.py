"""Shared simulated work-order and simulated notification persistence helpers."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import (
    CategoryMaster,
    DepartmentDirectory,
    Grievance,
    SimulatedNotification,
    WorkOrder,
)
from backend.app.services.audit import append_audit_event
from backend.app.services.redaction import REDACTED_LOCATION


def record_simulated_notification(
    session: Session,
    *,
    grievance_id: str,
    department: DepartmentDirectory | None,
    message_summary: str,
) -> str:
    """Persist a non-operational mock webhook / notification entry (never dispatched)."""
    notif_id = f"NOTIF-SIM-{uuid4().hex[:10].upper()}"
    session.add(
        SimulatedNotification(
            id=notif_id,
            grievance_id=grievance_id,
            department_id=department.department_id if department else None,
            channel=department.contact_channel if department else "simulated_internal_queue",
            target_placeholder=(
                department.contact_email_demo if department else "review-queue@example.invalid"
            ),
            mock_webhook_id=(
                department.mock_webhook_id if department else "MOCK-WEBHOOK-HUMAN-REVIEW"
            ),
            message_summary=message_summary[:500],
            is_simulated=True,
            dispatched_externally=False,
        )
    )
    return notif_id


def issue_simulated_work_order(
    session: Session,
    *,
    grievance_id: str,
    department_id: str,
    subcategory: str | None,
    location: str | None,
    category: CategoryMaster | None,
    actor_type: str,
    actor_name: str,
    created_by: str,
    model_name: str | None = None,
    confidence: float | None = None,
    policy_result: str | None = None,
    grievance: Grievance | None = None,
    sensitive: bool = False,
    identity_hiding: bool = False,
) -> tuple[str, str]:
    """Create simulated WorkOrder, audit event, and notification without external dispatch."""
    existing = session.scalars(
        select(WorkOrder).where(WorkOrder.grievance_id == grievance_id).limit(1)
    ).first()
    if existing is not None:
        return existing.work_order_id, ""

    is_protected = bool(
        sensitive
        or identity_hiding
        or (grievance is not None and (grievance.sensitive or grievance.identity_hiding))
    )
    safe_sub = "protected sensitive case" if is_protected else (subcategory or "civic issue")
    safe_loc = REDACTED_LOCATION if is_protected else (location or "reported locality")

    work_order_id = f"WO-SIM-{uuid4().hex[:10].upper()}"
    session.add(
        WorkOrder(
            work_order_id=work_order_id,
            grievance_id=grievance_id,
            department_id=department_id,
            assignee=category.default_assignee if category else "Duty Officer (Demo)",
            is_simulated=True,
            status="SIMULATED_CREATED",
            summary=(
                f"Simulated mock work order for {safe_sub} at "
                f"{safe_loc}. External contacts/webhooks NOT called."
            ),
            created_by=created_by,
        )
    )
    audit_id = append_audit_event(
        session,
        grievance=grievance,
        grievance_id=grievance_id,
        actor_type=actor_type,
        actor_name=actor_name,
        model_name=model_name,
        action="CREATE_MOCK_WORK_ORDER",
        output_summary=f"Created simulated work order {work_order_id} (no external dispatch).",
        confidence=confidence,
        policy_result=policy_result,
        tool_name="create_mock_work_order",
        tool_result=f"SUCCESS:{work_order_id}",
    )
    dept_wo = session.get(DepartmentDirectory, department_id)
    wh = dept_wo.mock_webhook_id if dept_wo else "MOCK-WEBHOOK"
    record_simulated_notification(
        session,
        grievance_id=grievance_id,
        department=dept_wo,
        message_summary=(
            f"Simulated dispatch notice for {work_order_id} -> {wh}. "
            "External email/webhook NOT contacted."
        ),
    )
    return work_order_id, audit_id
