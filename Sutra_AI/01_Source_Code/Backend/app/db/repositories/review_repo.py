"""Repository for officer human-review queue items."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import ReviewQueueItem


class ReviewRepository:
    """Data-access helper for ReviewQueueItem."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, item_id: str) -> ReviewQueueItem | None:
        return self.session.get(ReviewQueueItem, item_id)

    def get_by_grievance(self, grievance_id: str) -> ReviewQueueItem | None:
        return self.session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.grievance_id == grievance_id)
        ).first()

    def list(self, *, status: str | None = "PENDING", limit: int = 100) -> list[ReviewQueueItem]:
        stmt = select(ReviewQueueItem)
        if status:
            stmt = stmt.where(ReviewQueueItem.review_status == status)
        stmt = stmt.order_by(ReviewQueueItem.created_at.desc()).limit(limit)
        return list(self.session.scalars(stmt).all())
