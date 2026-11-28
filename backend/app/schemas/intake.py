"""Pydantic schemas for structured intake and confidence contract."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ConfidenceLevel = Literal["HIGH", "MEDIUM", "LOW", "INVALID"]
SentimentLabel = Literal["CALM", "CONCERNED", "DISTRESSED", "URGENT"]
AffectedScope = Literal["INDIVIDUAL", "LOCALITY", "PUBLIC_HAZARD"]


class IntakeDraftRequest(BaseModel):
    complaint_text: str = Field(..., min_length=3, max_length=4000)
    language: str = Field(default="en", max_length=16)
    location_hint: str | None = Field(default=None, max_length=255)
    taluka_hint: str | None = Field(default=None, max_length=100)
    locality_hint: str | None = Field(default=None, max_length=120)
    citizen_id: str = Field(default="demo-citizen", max_length=128)


class IntakeExtractionOutput(BaseModel):
    """Structured extraction output returned by LLM or deterministic fallback."""

    description: str = Field(..., min_length=3, max_length=2000)
    category_id: str | None = None
    subcategory: str | None = None
    taluka: str | None = None
    locality: str | None = None
    location: str | None = None
    urgency: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] = "MEDIUM"
    sentiment: SentimentLabel = "CONCERNED"
    affected_scope: AffectedScope = "LOCALITY"
    missing_information: list[str] = Field(default_factory=list)
    confidence: float | None = None
    concise_rationale: str = ""


class IntakeDraftResponse(BaseModel):
    """Draft presented to the citizen for mandatory confirmation before submission."""

    thread_id: str
    grievance_id: str
    original_text: str
    language: str
    description: str
    category_id: str | None
    category: str | None
    subcategory: str | None
    department_id: str | None
    department_name: str | None
    taluka: str | None
    locality: str | None
    location: str | None
    urgency: str
    priority: str
    sentiment: str = "CONCERNED"
    affected_scope: str = "LOCALITY"
    missing_information: list[str]
    confidence: float | None
    confidence_level: ConfidenceLevel
    confidence_notice: str
    sensitive: bool
    identity_hiding: bool
    auto_resolution_allowed: bool
    policy_preview: str
    confirmation_required: bool = True
    llm_mode: str
    trace_id: str | None = None
    data_origin: str = "SYNTHETIC_DEMO"
