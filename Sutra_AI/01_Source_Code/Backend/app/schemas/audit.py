"""Pydantic schemas for audit events and Langfuse trace summaries."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AuditEventOut(BaseModel):
    event_id: str
    grievance_id: str
    actor_type: str
    actor_name: str
    model_name: str | None = None
    action: str
    output_summary: str
    confidence: float | None = None
    policy_result: str | None = None
    tool_name: str | None = None
    tool_result: str | None = None
    timestamp: datetime


class TraceSpanOut(BaseModel):
    span_name: str
    started_at: str
    ended_at: str
    latency_ms: float
    input: Any = None
    output: Any = None
    attributes: dict[str, Any]


class TraceRecordOut(BaseModel):
    trace_id: str
    grievance_id: str
    scenario_label: str | None = None
    langfuse_mode: str
    langfuse_url: str | None = None
    created_at: str
    spans: list[TraceSpanOut]
