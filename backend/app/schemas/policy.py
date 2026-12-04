"""Pydantic schemas for deterministic policy evaluation."""

from __future__ import annotations

from pydantic import BaseModel


class PolicyEvaluationResult(BaseModel):
    policy_decision: str
    policy_reason: str
    human_review_required: bool
    sensitive: bool
    identity_hiding: bool
    auto_resolution_allowed: bool
    blocking_flags: list[str]
    confidence: float | None
    confidence_level: str
    ml_sensitive_flagged: bool = False
    ml_sensitive_probability: float | None = None
