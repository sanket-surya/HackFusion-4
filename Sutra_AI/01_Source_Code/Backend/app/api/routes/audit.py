"""Audit trail endpoints with role-based redaction for sensitive grievances."""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import AuditLog, Grievance
from backend.app.db.session import get_actor_db
from backend.app.schemas.audit import AuditEventOut
from backend.app.security.auth import (
    ActorContext,
    can_view_sensitive,
    get_actor_context,
    require_officer,
)
from backend.app.services.redaction import REDACTED_TEXT

router = APIRouter(prefix="/api/audit-logs", tags=["audit"])


def audit_events_to_out(
    db: Session, rows: Sequence[AuditLog], actor: ActorContext
) -> list[AuditEventOut]:
    """Convert AuditLog rows to API models, masking sensitive summaries for public callers."""
    if not rows:
        return []
    grievance_ids = {r.grievance_id for r in rows}
    grievances_by_id = {
        g.grievance_id: g
        for g in db.scalars(
            select(Grievance).where(Grievance.grievance_id.in_(grievance_ids))
        ).all()
    }
    outs: list[AuditEventOut] = []
    for row in rows:
        g = grievances_by_id.get(row.grievance_id)
        is_protected = bool(g is not None and (g.sensitive or g.identity_hiding))
        masked = is_protected and not can_view_sensitive(
            actor, citizen_id=g.citizen_id if g else None
        )
        outs.append(
            AuditEventOut(
                event_id=row.event_id,
                grievance_id=row.grievance_id,
                actor_type=row.actor_type,
                actor_name="[REDACTED]" if masked else row.actor_name,
                model_name=row.model_name,
                action=row.action,
                output_summary=REDACTED_TEXT if masked else row.output_summary,
                confidence=row.confidence,
                policy_result=row.policy_result,
                tool_name=row.tool_name,
                tool_result="[REDACTED]" if (masked and row.tool_result) else row.tool_result,
                timestamp=row.timestamp,
            )
        )
    return outs


@router.get("", response_model=list[AuditEventOut])
def list_audit_logs(
    grievance_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[AuditEventOut]:
    """List global audit events (officer-only unscoped; sensitive text masked for public)."""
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
    return audit_events_to_out(db, rows, actor)


@router.get("/{grievance_id}", response_model=list[AuditEventOut])
def get_audit_logs_for_grievance(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[AuditEventOut]:
    """Return chronological audit trail for a grievance (sensitive details redacted)."""
    stmt = (
        select(AuditLog)
        .where(AuditLog.grievance_id == grievance_id)
        .order_by(AuditLog.timestamp.asc())
    )
    rows = db.scalars(stmt).all()
    return audit_events_to_out(db, rows, actor)
