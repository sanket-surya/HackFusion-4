"""Pydantic schemas for human review queue."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class ReviewQueueItemOut(BaseModel):
    id: str
    grievance_id: str
    reason: str
    priority: str
    sensitive: bool
    identity_hiding: bool
    confidence: float | None
    confidence_level: str
    assigned_officer_id: str | None
    review_status: str
    decision_summary: str | None
    reviewed_by: str | None
    reviewed_at: datetime | None
    created_at: datetime
    grievance_status: str | None = None
    category_id: str | None = None
    subcategory: str | None = None
    department_id: str | None = None
    sentiment: str | None = None
    affected_scope: str | None = None
    redacted_summary: str = ""
    policy_reason: str = ""
    sla_risk: str | None = None


class ReviewActionRequest(BaseModel):
    action: str  # APPROVE | OVERRIDE | REQUEST_INFO | ESCALATE
    decision_summary: str
    department_id: str | None = None
    new_status: str | None = None
