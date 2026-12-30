"""Simulated work-order listing and officer-controlled creation endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import CategoryMaster, DepartmentDirectory, Grievance, WorkOrder
from backend.app.db.session import get_actor_db
from backend.app.schemas.grievance import WorkOrderCreateRequest, WorkOrderOut
from backend.app.security.auth import (
    ActorContext,
    can_view_sensitive,
    get_actor_context,
    require_officer,
)
from backend.app.services.cache import get_cache
from backend.app.services.email_notifications import notify_grievance_event
from backend.app.services.redaction import REDACTED_TEXT
from backend.app.services.work_orders import issue_simulated_work_order

router = APIRouter(prefix="/api/work-orders", tags=["work-orders"])


@router.get("", response_model=list[WorkOrderOut])
def list_work_orders(
    grievance_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[WorkOrderOut]:
    """List controlled simulated work orders (redacting summaries for protected grievances)."""
    stmt = select(WorkOrder)
    if grievance_id:
        stmt = stmt.where(WorkOrder.grievance_id == grievance_id)
    stmt = stmt.order_by(WorkOrder.created_at.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    if not rows:
        return []

    gids = {w.grievance_id for w in rows}
    grievances_by_id = {
        g.grievance_id: g
        for g in db.scalars(select(Grievance).where(Grievance.grievance_id.in_(gids))).all()
    }
    outs: list[WorkOrderOut] = []
    for w in rows:
        g = grievances_by_id.get(w.grievance_id)
        is_protected = bool(g is not None and (g.sensitive or g.identity_hiding))
        masked = is_protected and not can_view_sensitive(
            actor, citizen_id=g.citizen_id if g else None
        )
        outs.append(
            WorkOrderOut(
                work_order_id=w.work_order_id,
                grievance_id=w.grievance_id,
                department_id=w.department_id,
                assignee=w.assignee,
                is_simulated=True,
                status=w.status,
                summary=REDACTED_TEXT if masked else w.summary,
                created_by=w.created_by,
                created_at=w.created_at,
            )
        )
    return outs


@router.post("", response_model=WorkOrderOut)
def create_work_order(
    payload: WorkOrderCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> WorkOrderOut:
    """Manually issue a controlled simulated work order (officer-only)."""
    require_officer(actor, detail="Creating a work order requires an authorised officer.")
    grievance = db.get(Grievance, payload.grievance_id)
    if grievance is None:
        raise HTTPException(
            status_code=404, detail=f"Grievance {payload.grievance_id} not found."
        )

    cat = db.get(CategoryMaster, grievance.category_id) if grievance.category_id else None
    dept_id = (
        payload.department_id
        or grievance.department_id
        or (cat.responsible_department_id if cat else None)
    )
    if not dept_id:
        raise HTTPException(
            status_code=400, detail="A valid department_id is required to create a work order."
        )
    dept = db.get(DepartmentDirectory, dept_id)
    if dept is None:
        raise HTTPException(status_code=400, detail=f"Department {dept_id} does not exist.")

    grievance.department_id = dept.department_id
    grievance.department_assigned = dept.department_name
    work_order_id, _ = issue_simulated_work_order(
        db,
        grievance_id=grievance.grievance_id,
        department_id=dept.department_id,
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
    if grievance.status in {"DRAFT", "CONFIRMED", "HUMAN_REVIEW_REQUIRED"}:
        grievance.status = "OFFICER_APPROVED"
    db.commit()
    get_cache().invalidate_prefix("hotspots:")

    wo = db.get(WorkOrder, work_order_id)
    if wo is None:
        raise HTTPException(status_code=500, detail="Work order failed to persist.")
    try:
        notify_grievance_event(
            grievance_id=grievance.grievance_id,
            citizen_event="STATUS_CHANGED",
            officer_event="WORK_ORDER_CREATED",
            event_version=f"wo:{wo.work_order_id}",
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Work-order email hook skipped: %s", exc)
    return WorkOrderOut(
        work_order_id=wo.work_order_id,
        grievance_id=wo.grievance_id,
        department_id=wo.department_id,
        assignee=wo.assignee,
        is_simulated=True,
        status=wo.status,
        summary=wo.summary,
        created_by=wo.created_by,
        created_at=wo.created_at,
    )
