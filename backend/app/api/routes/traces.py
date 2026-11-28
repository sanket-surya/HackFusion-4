"""Observability endpoints exposing sanitized Langfuse / local trace logs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import Grievance
from backend.app.db.session import get_db
from backend.app.observability.langfuse_client import list_traces, load_trace
from backend.app.schemas.audit import TraceRecordOut
from backend.app.security.auth import ActorContext, get_actor_context

router = APIRouter(prefix="/api/traces", tags=["observability"])


def _sanitize_trace_for_viewer(
    record: dict[str, Any], *, is_officer: bool, db: Session
) -> dict[str, Any]:
    if is_officer:
        return record
    grievance_id = str(record.get("grievance_id") or "")
    row = db.get(Grievance, grievance_id) if grievance_id else None
    if row is None or not (row.sensitive or row.identity_hiding):
        return record
    sanitized_spans: list[dict[str, Any]] = []
    for sp in record.get("spans", []):
        attrs = dict(sp.get("attributes") or {})
        attrs.pop("policy_reason", None)
        attrs.pop("retrieved_ids", None)
        sanitized_spans.append({**sp, "attributes": attrs})
    return {**record, "spans": sanitized_spans}


@router.get("", response_model=list[TraceRecordOut])
def get_recent_traces(
    limit: int = Query(default=25, ge=1, le=100),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> list[dict[str, object]]:
    """Return recent observability trace records (sanitized for non-officer viewers)."""
    is_officer = actor.role in {"officer", "admin", "officer_basic"}
    records = list_traces(settings=get_settings(), limit=limit)
    return [_sanitize_trace_for_viewer(r, is_officer=is_officer, db=db) for r in records]


@router.get("/{trace_id}", response_model=TraceRecordOut)
def get_trace_by_id(
    trace_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Return a single trace by trace_id (sensitive details redacted for public viewers)."""
    record = load_trace(trace_id, settings=get_settings())
    if record is None:
        raise HTTPException(status_code=404, detail=f"Trace {trace_id} not found.")
    is_officer = actor.role in {"officer", "admin", "officer_basic"}
    return _sanitize_trace_for_viewer(record, is_officer=is_officer, db=db)
