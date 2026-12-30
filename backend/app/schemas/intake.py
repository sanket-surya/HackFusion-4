"""Pydantic schemas for structured intake and confidence contract."""

from __future__ import annotations

from typing import Any, Literal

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
    submitted_at_override: str | None = Field(default=None, max_length=64)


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
    clarification_questions: list[str] = Field(default_factory=list)
    alternative_departments: list[dict[str, Any]] = Field(default_factory=list)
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
    prompt_injection_detected: bool = False
    prompt_injection_triggers: list[str] = Field(default_factory=list)
    data_origin: str = "SYNTHETIC_DEMO"
    is_ai_recommendation: bool = True
    ai_disclaimer: str = (
        "AI-generated summary, classification, and risk scores are advisory recommendations only, "
        "not verified facts."
    )


class VoiceIntakeRequest(BaseModel):
    """Voice complaint payload supporting base64 audio and/or transcript input."""

    audio_base64: str | None = Field(default=None, max_length=2_000_000)
    audio_filename: str = Field(default="voice_note.wav", max_length=255)
    mime_type: str = Field(default="audio/wav", max_length=64)
    transcript_override: str | None = Field(default=None, min_length=3, max_length=4000)
    language: str = Field(default="en", max_length=16)
    location_hint: str | None = Field(default=None, max_length=255)
    taluka_hint: str | None = Field(default=None, max_length=100)
    locality_hint: str | None = Field(default=None, max_length=120)
    citizen_id: str = Field(default="demo-citizen", max_length=128)
    submitted_at_override: str | None = Field(default=None, max_length=64)


class VoiceIntakeResponse(IntakeDraftResponse):
    """Draft response enriched with voice transcription metadata."""

    transcribed_text: str
    transcription_mode: str
    audio_filename: str
