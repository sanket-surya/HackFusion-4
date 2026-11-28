"""Audit trail endpoints (concise decision summaries only; zero chain-of-thought)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import AuditLog
from backend.app.db.session import get_db
from backend.app.schemas.audit import AuditEventOut
from backend.app.security.auth import ActorContext, get_actor_context, require_officer

router = APIRouter(prefix="/api/audit-logs", tags=["audit"])


def _to_out(row: AuditLog) -> AuditEventOut:
    return AuditEventOut(
        event_id=row.event_id,
        grievance_id=row.grievance_id,
        actor_type=row.actor_type,
        actor_name=row.actor_name,
        model_name=row.model_name,
        action=row.action,
        output_summary=row.output_summary,
        confidence=row.confidence,
        policy_result=row.policy_result,
        tool_name=row.tool_name,
        tool_result=row.tool_result,
        timestamp=row.timestamp,
    )


@router.get("", response_model=list[AuditEventOut])
def list_audit_logs(
    grievance_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> list[AuditEventOut]:
    """List global audit events (officer-only unless scoped to a specific grievance_id)."""
    if grievance_id is None:
        require_officer(
            actor,
            detail="Global audit log listing is restricted to authorised officers.",
        )

    stmt = select(AuditLog)
    if grievance_id:
        stmt = stmt.where(AuditLog.grievance_id == grievance_id)
    stmt = stmt.order_by(AuditLog.timestamp.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    return [_to_out(r) for r in rows]


@router.get("/{grievance_id}", response_model=list[AuditEventOut])
def get_audit_logs_for_grievance(
    grievance_id: str,
    db: Session = Depends(get_db),
) -> list[AuditEventOut]:
    """Return chronological audit trail for a specific grievance."""
    stmt = (
        select(AuditLog)
        .where(AuditLog.grievance_id == grievance_id)
        .order_by(AuditLog.timestamp.asc())
    )
    rows = db.scalars(stmt).all()
    return [_to_out(r) for r in rows]
