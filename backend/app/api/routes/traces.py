"""Observability endpoints exposing sanitized Langfuse / local trace logs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import GraphCheckpoint, Grievance
from backend.app.db.session import get_actor_db
from backend.app.observability.langfuse_client import list_traces, load_trace
from backend.app.schemas.audit import TraceRecordOut
from backend.app.security.auth import ActorContext, can_view_sensitive, get_actor_context

router = APIRouter(prefix="/api/traces", tags=["observability"])

_SENSITIVE_SPAN_KEYS = (
    "policy_reason",
    "retrieved_ids",
    "category_suggestion",
    "department_id",
    "possible_duplicate_ids",
    "location",
    "taluka",
    "locality",
    "blocking_flags",
    "ml_sensitive_flagged",
    "ml_sensitive_probability",
    "audio_filename",
    "route",
)


def _is_grievance_protected(db: Session, grievance_id: str) -> tuple[bool, str | None]:
    if not grievance_id:
        return False, None
    row = db.get(Grievance, grievance_id)
    if row is not None:
        return bool(row.sensitive or row.identity_hiding), row.citizen_id
    # Aggregate across all matching GraphCheckpoint rows so same-timestamp writes cannot
    # accidentally return an earlier pre-classification checkpoint (sensitive=False).
    ckpts = db.scalars(
        select(GraphCheckpoint).order_by(
            GraphCheckpoint.updated_at.desc(),
            GraphCheckpoint.checkpoint_id.desc(),
        )
    )
    found_any = False
    is_prot = False
    cit_id: str | None = None
    for ckpt in ckpts:
        state = ckpt.state_json or {}
        if state.get("grievance_id") == grievance_id:
            found_any = True
            if (
                state.get("sensitive")
                or state.get("identity_hiding")
                or state.get("ml_sensitive_flagged")
            ):
                is_prot = True
            if cit_id is None and state.get("citizen_id"):
                cit_id = str(state["citizen_id"])
    if found_any:
        return is_prot, cit_id
    return False, None


def _sanitize_trace_for_viewer(
    record: dict[str, Any], *, actor: ActorContext, db: Session
) -> dict[str, Any]:
    grievance_id = str(record.get("grievance_id") or "")
    is_protected, citizen_id = _is_grievance_protected(db, grievance_id)
    if not is_protected or can_view_sensitive(actor, citizen_id=citizen_id, allow_basic=False):
        return record
    sanitized_spans: list[dict[str, Any]] = []
    for sp in record.get("spans", []):
        attrs = dict(sp.get("attributes") or {})
        for key in _SENSITIVE_SPAN_KEYS:
            attrs.pop(key, None)
        sanitized_spans.append({**sp, "input": None, "output": None, "attributes": attrs})
    return {**record, "langfuse_url": None, "spans": sanitized_spans}


@router.get("", response_model=list[TraceRecordOut])
def get_recent_traces(
    limit: int = Query(default=25, ge=1, le=100),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[dict[str, object]]:
    """Return recent observability trace records (sanitized for non-officer viewers)."""
    records = list_traces(settings=get_settings(), limit=limit)
    return [_sanitize_trace_for_viewer(r, actor=actor, db=db) for r in records]


@router.get("/{trace_or_grievance_id}", response_model=TraceRecordOut)
def get_trace_by_id(
    trace_or_grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, object]:
    """Fetch a trace by either Langfuse trace_id (trace-...) or grievance_id (GRV-...)."""
    cfg = get_settings()
    record = load_trace(trace_or_grievance_id, settings=cfg)
    if record is None and trace_or_grievance_id.upper().startswith("GRV-"):
        row = db.get(Grievance, trace_or_grievance_id)
        resolved_trace_id = row.trace_id if row else None
        if not resolved_trace_id:
            for ckpt in db.scalars(
                select(GraphCheckpoint).order_by(
                    GraphCheckpoint.updated_at.desc(),
                    GraphCheckpoint.checkpoint_id.desc(),
                )
            ):
                st = ckpt.state_json or {}
                if st.get("grievance_id") == trace_or_grievance_id and st.get("trace_id"):
                    resolved_trace_id = str(st["trace_id"])
                    break
        if resolved_trace_id:
            record = load_trace(resolved_trace_id, settings=cfg)

    if record is None:
        raise HTTPException(
            status_code=404, detail=f"Trace {trace_or_grievance_id} not found."
        )
    return _sanitize_trace_for_viewer(record, actor=actor, db=db)
