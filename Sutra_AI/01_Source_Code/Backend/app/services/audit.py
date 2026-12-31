"""Centralized audit trail persistence service (zero chain-of-thought exposure)."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy.orm import Session

from backend.app.db.models import AuditLog, Grievance


def append_audit_event(
    session: Session,
    *,
    grievance_id: str,
    actor_type: str,
    actor_name: str,
    action: str,
    output_summary: str,
    grievance: Grievance | None = None,
    model_name: str | None = None,
    confidence: float | None = None,
    policy_result: str | None = None,
    tool_name: str | None = None,
    tool_result: str | None = None,
) -> str:
    """Persist a concise, non-CoT AuditLog row and append it to Grievance.audit_event_ids."""
    event_id = f"AUD-{uuid4().hex[:12].upper()}"
    session.add(
        AuditLog(
            event_id=event_id,
            grievance_id=grievance_id,
            actor_type=actor_type,
            actor_name=actor_name,
            model_name=model_name,
            action=action,
            output_summary=output_summary[:500],
            confidence=confidence,
            policy_result=policy_result,
            tool_name=tool_name,
            tool_result=tool_result,
        )
    )
    if grievance is not None:
        events = list(grievance.audit_event_ids or [])
        events.append(event_id)
        grievance.audit_event_ids = events
    return event_id
