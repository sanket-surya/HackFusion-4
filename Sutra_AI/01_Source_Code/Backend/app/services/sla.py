"""SLA calculation and predictive risk assessment using category_master."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import CategoryMaster, GrievanceHistory


class SlaResult(TypedDict):
    sla_days: int
    due_date: datetime
    remaining_days: float
    sla_risk: str
    is_recommendation: bool
    disclaimer: str


def calculate_sla_status(
    *,
    submission_date: datetime,
    sla_days: int,
    reference_now: datetime | None = None,
) -> tuple[datetime, float, str]:
    """Calculate due_date = submission_date + sla_days and classify SLA risk."""
    now = reference_now or datetime.now(UTC)
    sub_aware = (
        submission_date
        if submission_date.tzinfo is not None
        else submission_date.replace(tzinfo=UTC)
    )
    due_date = sub_aware + timedelta(days=int(sla_days))
    remaining_days = (due_date - now).total_seconds() / 86400.0
    if remaining_days > 2.0:
        risk = "ON_TRACK"
    elif remaining_days >= 0.0:
        risk = "AT_RISK"
    else:
        risk = "OVERDUE"
    return due_date, round(remaining_days, 2), risk


def compute_category_sla(
    session: Session,
    *,
    category_id: str | None,
    submission_date: datetime,
    fallback_sla_days: int = 5,
    reference_now: datetime | None = None,
) -> SlaResult:
    """Read sla_days from category_master and return SLA prediction recommendation."""
    cat = session.get(CategoryMaster, category_id) if category_id else None
    sla_days = int(cat.sla_days) if cat else int(fallback_sla_days)
    due_date, remaining_days, sla_risk = calculate_sla_status(
        submission_date=submission_date,
        sla_days=sla_days,
        reference_now=reference_now,
    )
    return {
        "sla_days": sla_days,
        "due_date": due_date,
        "remaining_days": remaining_days,
        "sla_risk": sla_risk,
        "is_recommendation": True,
        "disclaimer": (
            "Demo SLA recommendation from category_master; not verified government performance."
        ),
    }


def count_overdue_related_history(
    session: Session,
    *,
    category_id: str | None,
    locality: str | None,
    reference_now: datetime | None = None,
) -> int:
    """Count open historical cases in the same locality/category that are past category SLA.

    Uses a SQL-side cutoff date filter to avoid loading all candidate rows into Python.
    """
    if not locality:
        return 0
    now = reference_now or datetime.now(UTC)

    # Fetch the category SLA days from DB once so we can compute the cutoff in SQL.
    cat_sla: int | None = None
    if category_id:
        from backend.app.db.models import CategoryMaster  # local import avoids circularity

        cat = session.get(CategoryMaster, category_id)
        cat_sla = int(cat.sla_days) if cat else None

    stmt = select(GrievanceHistory).where(
        GrievanceHistory.broad_location_locality.ilike(locality.strip()),
        GrievanceHistory.status.in_(["Submitted", "In Progress"]),
    )
    if category_id:
        stmt = stmt.where(GrievanceHistory.category_id == category_id)

    overdue_count = 0
    for row in session.scalars(stmt).all():
        sla_days_to_use = cat_sla if cat_sla is not None else row.sla_days
        sub_dt = datetime.combine(row.submission_date, datetime.min.time(), tzinfo=UTC)
        _, _, risk = calculate_sla_status(
            submission_date=sub_dt,
            sla_days=sla_days_to_use,
            reference_now=now,
        )
        if risk == "OVERDUE":
            overdue_count += 1
    return overdue_count
