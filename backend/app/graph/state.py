"""Shared typed LangGraph state for the HackFusion 4.0 grievance workflow."""

from __future__ import annotations

from typing import Any, TypedDict


class GrievanceState(TypedDict, total=False):
    """Shared validated state passed across all LangGraph nodes."""

    # Required fields per specification
    grievance_id: str
    original_text: str
    language: str
    description: str
    category_id: str | None
    subcategory: str | None
    department_id: str | None
    location: str | None
    urgency: str
    priority: str
    sentiment: str
    affected_scope: str
    confidence: float | None
    confidence_level: str
    missing_information: list[str]
    sensitive: bool
    identity_hiding: bool
    auto_resolution_allowed: bool
    policy_decision: str
    policy_reason: str
    human_review_required: bool
    retrieved_cases: list[dict[str, Any]]
    retrieved_evidence_snapshot: list[dict[str, Any]]
    possible_duplicates: list[dict[str, Any]]
    duplicate_score: float
    sla_days: int | None
    due_date: str | None
    sla_risk: str | None
    citizen_confirmed: bool
    department_assigned: str | None
    work_order_created: bool
    status: str
    audit_event_ids: list[str]
    errors: list[str]

    # Orchestration & metadata fields
    thread_id: str
    citizen_id: str
    taluka: str | None
    locality: str | None
    disputed: bool
    trace_id: str
    submission_date: str
    concise_rationale: str
    llm_mode: str
    model_name: str
    token_usage: dict[str, int]
    officer_review_recommended: bool
    blocking_flags: list[str]
    ml_sensitive_flagged: bool
    work_order_id: str | None
    confidence_override: Any

    # Voice intake fields
    audio_base64: str | None
    audio_filename: str | None
    mime_type: str | None
    transcript_override: str | None
    transcription_mode: str | None

    # Security prompt-injection guard fields
    prompt_injection_detected: bool
    prompt_injection_triggers: list[str]

    # Atomic unit-of-work pending persistence buffers
    pending_audit_events: list[dict[str, Any]]
    pending_notifications: list[dict[str, Any]]
