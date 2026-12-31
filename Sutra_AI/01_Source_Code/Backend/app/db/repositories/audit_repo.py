"""Repository for immutable audit log events."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import AuditLog


class AuditRepository:
    """Data-access helper for AuditLog."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def list_for_grievance(self, grievance_id: str) -> list[AuditLog]:
        return list(
            self.session.scalars(
                select(AuditLog)
                .where(AuditLog.grievance_id == grievance_id)
                .order_by(AuditLog.timestamp.asc())
            ).all()
        )

    def list_recent(self, *, limit: int = 100) -> list[AuditLog]:
        return list(
            self.session.scalars(
                select(AuditLog).order_by(AuditLog.timestamp.desc()).limit(limit)
            ).all()
        )
