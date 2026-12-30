"""Repository for active Grievance records."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Grievance


class GrievanceRepository:
    """Data-access helper for active grievances."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, grievance_id: str) -> Grievance | None:
        return self.session.get(Grievance, grievance_id)

    def list(
        self,
        *,
        status: str | None = None,
        category_id: str | None = None,
        department_id: str | None = None,
        taluka: str | None = None,
        limit: int = 100,
    ) -> list[Grievance]:
        stmt = select(Grievance)
        if status:
            stmt = stmt.where(Grievance.status == status)
        if category_id:
            stmt = stmt.where(Grievance.category_id == category_id)
        if department_id:
            stmt = stmt.where(Grievance.department_id == department_id)
        if taluka:
            stmt = stmt.where(Grievance.taluka.ilike(f"%{taluka}%"))
        stmt = stmt.order_by(Grievance.created_at.desc()).limit(limit)
        return list(self.session.scalars(stmt).all())
