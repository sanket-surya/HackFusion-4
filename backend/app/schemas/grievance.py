"""Pydantic schemas for grievances, evidence, duplicates, and SLA predictions."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class RetrievedCaseOut(BaseModel):
    grievance_id: str
    source_type: str
    redacted_summary: str
    category_id: str | None = None
    taluka: str | None = None
    locality: str | None = None
    submission_date: str | None = None
    status: str | None = None
    similarity: float
    evidence_notice: str = "Supporting evidence only. Not a final decision."


class DuplicateMatchOut(BaseModel):
    id: str | None = None
    new_grievance_id: str
    related_grievance_id: str
    related_source_type: str
    related_status: str | None = None
    duplicate_score: float
    text_similarity: float
    location_similarity: float
    time_proximity: float
    alert_level: str
    review_status: str
    note: str = "Preserved both grievance IDs; no silent merge."


class SlaPredictionOut(BaseModel):
    grievance_id: str
    category_id: str | None = None
    sla_days: int
    submission_date: datetime
    due_date: datetime
    remaining_days: float
    sla_risk: str
    is_recommendation: bool = True
    disclaimer: str = (
        "Demo SLA recommendation from category_master; not verified government performance."
    )


class WorkOrderOut(BaseModel):
    work_order_id: str
    grievance_id: str
    department_id: str
    assignee: str
    is_simulated: bool = True
    status: str
    summary: str
    created_by: str
    created_at: datetime


class WorkOrderCreateRequest(BaseModel):
    """Officer-only simulated work-order creation request."""

    grievance_id: str
    department_id: str | None = None
    note: str = ""


class GrievanceSubmitRequest(BaseModel):
    thread_id: str | None = None
    original_text: str | None = Field(default=None, max_length=4000)
    language: str = "en"
    description: str | None = Field(default=None, max_length=2000)
    category_id: str | None = None
    subcategory: str | None = None
    location: str | None = None
    taluka: str | None = None
    locality: str | None = None
    urgency: str | None = None
    citizen_confirmed: bool = True
    disputed: bool = False
    citizen_id: str = "demo-citizen"
    submitted_at_override: str | None = None
    # Optional override used for automated testing of malformed/missing/low confidence
    confidence_override: Any = None


class GrievanceAssignRequest(BaseModel):
    department_id: str
    assignee: str | None = None
    note: str | None = None


class GrievanceStatusUpdateRequest(BaseModel):
    status: str
    note: str = ""
    disputed: bool | None = None
    review_decision: str | None = None


class GrievanceOut(BaseModel):
    grievance_id: str
    citizen_id: str
    original_text: str
    language: str
    description: str
    category_id: str | None
    subcategory: str | None
    department_id: str | None
    taluka: str | None
    locality: str | None
    location: str | None
    urgency: str
    priority: str
    sentiment: str = "CONCERNED"
    affected_scope: str = "LOCALITY"
    confidence: float | None
    confidence_level: str
    missing_information: list[str]
    sensitive: bool
    identity_hiding: bool
    auto_resolution_allowed: bool
    policy_decision: str
    policy_reason: str
    human_review_required: bool
    citizen_confirmed: bool
    disputed: bool
    department_assigned: str | None
    work_order_created: bool
    sla_days: int | None
    submission_date: datetime
    due_date: datetime | None
    sla_risk: str | None
    status: str
    audit_event_ids: list[str]
    trace_id: str | None
    thread_id: str | None
    data_origin: str
    redacted_for_viewer: bool = False
    retrieved_cases: list[RetrievedCaseOut] = Field(default_factory=list)
    possible_duplicates: list[DuplicateMatchOut] = Field(default_factory=list)
    duplicate_score: float = 0.0
    work_orders: list[WorkOrderOut] = Field(default_factory=list)
    policy_receipt: PolicyReceiptOut | None = None
    is_ai_recommendation: bool = True
    ai_disclaimer: str = (
        "AI-generated summary, classification, and risk scores are advisory recommendations only, "
        "not verified facts."
    )
    ai_notice: str = (
        "AI outputs, confidence, retrieved cases, and SLA predictions are recommendations, "
        "not verified facts. All data and actions are synthetic prototype demonstrations."
    )


class PolicyReceiptOut(BaseModel):
    category_flags: dict[str, object]
    rules_triggered: list[str]
    precedent_summary: str


class HotspotOut(BaseModel):
    taluka: str
    locality: str
    category_id: str
    total_cases: int
    open_cases: int
    overdue_cases: int
    repeat_links: int
    avg_sla_days: float
    hotspot_risk: str


class SimulatedNotificationOut(BaseModel):
    id: str
    grievance_id: str
    department_id: str | None = None
    channel: str
    target_placeholder: str
    mock_webhook_id: str
    message_summary: str
    is_simulated: bool = True
    dispatched_externally: bool = False
    created_at: datetime


class IncidentClusterOut(BaseModel):
    incident_cluster_id: str
    root_grievance_id: str
    category_id: str | None = None
    locality: str | None = None
    taluka: str | None = None
    linked_grievance_ids: list[str]
    max_duplicate_score: float
    highest_alert_level: str
    note: str = "Root incident grouping preserves every grievance ID independently; no merge."


class TimelineStepOut(BaseModel):
    """Single chronological event shown on citizen grievance status tracking."""

    event_id: str
    action: str
    actor_type: str
    summary: str
    policy_result: str | None = None
    timestamp: datetime


class CitizenStatusOut(BaseModel):
    """Citizen-facing grievance progress, SLA estimate, and audit timeline."""

    grievance_id: str
    status: str
    category_id: str | None = None
    subcategory: str | None = None
    department_id: str | None = None
    department_assigned: str | None = None
    human_review_required: bool
    work_order_created: bool
    work_order_ids: list[str] = Field(default_factory=list)
    sla_days: int | None = None
    sla_risk: str | None = None
    due_date: datetime | None = None
    remaining_days: float | None = None
    estimated_resolution_date: datetime | None = None
    redacted_for_viewer: bool = False
    timeline: list[TimelineStepOut] = Field(default_factory=list)


class AttachmentOut(BaseModel):
    """Persisted evidence attachment metadata with viewer-aware protected redaction."""

    id: str
    grievance_id: str
    filename: str
    mime_type: str
    size_bytes: int | None = None
    redacted: bool = False
    redacted_for_viewer: bool = False
    download_url: str | None = None
    evidence_role: str = "citizen"
    sha256_hash: str | None = None
    captured_at: datetime | None = None
    gps_lat: float | None = None
    gps_lon: float | None = None
    width: int | None = None
    height: int | None = None
    created_at: datetime


class OperationsMetricsOut(BaseModel):
    """Operational KPI summary across live intake, SLA, duplicates, and LLM resilience."""

    total_grievances: int
    intake_last_24h: int
    auto_routed_count: int
    auto_routed_pct: float
    human_review_pending: int
    sla_breach_count: int
    sla_breach_rate_pct: float
    duplicate_flagged_count: int
    duplicate_rate_pct: float
    work_orders_created: int
    top_categories: list[dict[str, Any]] = Field(default_factory=list)
    circuit_breaker: str
    llm_mode: str
    sla_monitor_running: bool
