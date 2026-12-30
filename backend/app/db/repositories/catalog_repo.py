"""Repository for dynamic department_directory, category_master, and history queries."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import CategoryMaster, DepartmentDirectory, GrievanceHistory


class CatalogRepository:
    """Data-access helper for departments, categories, and historical grievances."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def list_departments(self) -> list[DepartmentDirectory]:
        return list(
            self.session.scalars(
                select(DepartmentDirectory).order_by(DepartmentDirectory.department_id)
            ).all()
        )

    def get_department(self, department_id: str) -> DepartmentDirectory | None:
        return self.session.get(DepartmentDirectory, department_id)

    def list_categories(self) -> list[CategoryMaster]:
        return list(
            self.session.scalars(
                select(CategoryMaster).order_by(CategoryMaster.category_id)
            ).all()
        )

    def get_category(self, category_id: str) -> CategoryMaster | None:
        return self.session.get(CategoryMaster, category_id)

    def search_history(
        self,
        *,
        q: str | None = None,
        category_id: str | None = None,
        taluka: str | None = None,
        limit: int = 25,
    ) -> list[GrievanceHistory]:
        stmt = select(GrievanceHistory)
        if category_id:
            stmt = stmt.where(GrievanceHistory.category_id == category_id)
        if taluka:
            stmt = stmt.where(GrievanceHistory.broad_location_taluka.ilike(f"%{taluka}%"))
        if q:
            pattern = f"%{q}%"
            stmt = stmt.where(
                GrievanceHistory.complaint_text.ilike(pattern)
                | GrievanceHistory.broad_location_locality.ilike(pattern)
                | GrievanceHistory.broad_location_taluka.ilike(pattern)
                | GrievanceHistory.subcategory.ilike(pattern)
            )
        stmt = stmt.order_by(GrievanceHistory.submission_date.desc()).limit(limit)
        return list(self.session.scalars(stmt).all())
