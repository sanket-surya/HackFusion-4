"""Simulated work-order listing endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import WorkOrder
from backend.app.db.session import get_db
from backend.app.schemas.grievance import WorkOrderOut

router = APIRouter(prefix="/api/work-orders", tags=["work-orders"])


@router.get("", response_model=list[WorkOrderOut])
def list_work_orders(
    grievance_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[WorkOrderOut]:
    """List controlled simulated work orders (always marked is_simulated=True)."""
    stmt = select(WorkOrder)
    if grievance_id:
        stmt = stmt.where(WorkOrder.grievance_id == grievance_id)
    stmt = stmt.order_by(WorkOrder.created_at.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    return [
        WorkOrderOut(
            work_order_id=w.work_order_id,
            grievance_id=w.grievance_id,
            department_id=w.department_id,
            assignee=w.assignee,
            is_simulated=True,
            status=w.status,
            summary=w.summary,
            created_by=w.created_by,
            created_at=w.created_at,
        )
        for w in rows
    ]
