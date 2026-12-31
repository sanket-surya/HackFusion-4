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


def _build_protection_map(
    db: Session, grievance_ids: set[str]
) -> dict[str, tuple[bool, str | None]]:
    """Batch-resolve protection flags in 1 grievance query + at most 1 checkpoint scan."""
    clean_ids = {gid for gid in grievance_ids if gid}
    if not clean_ids:
        return {}
    result: dict[str, tuple[bool, str | None]] = {}
    for row in db.scalars(
        select(Grievance).where(Grievance.grievance_id.in_(clean_ids))
    ).all():
        result[row.grievance_id] = (
            bool(row.sensitive or row.identity_hiding),
            row.citizen_id,
        )

    missing_ids = clean_ids - set(result.keys())
    if missing_ids:
        ckpt_state: dict[str, list[object]] = {}
        # Single pass over checkpoints across all missing IDs (avoids O(N*M) full scans).
        ckpts = db.scalars(
            select(GraphCheckpoint).order_by(
                GraphCheckpoint.updated_at.desc(),
                GraphCheckpoint.checkpoint_id.desc(),
            )
        )
        for ckpt in ckpts:
            state = ckpt.state_json or {}
            gid = state.get("grievance_id")
            if gid not in missing_ids:
                continue
            entry = ckpt_state.setdefault(str(gid), [False, None])
            if (
                state.get("sensitive")
                or state.get("identity_hiding")
                or state.get("ml_sensitive_flagged")
            ):
                entry[0] = True
            if entry[1] is None and state.get("citizen_id"):
                entry[1] = str(state["citizen_id"])
        for gid, (is_prot, cit_id) in ckpt_state.items():
            result[gid] = (bool(is_prot), cit_id if isinstance(cit_id, str) else None)

    return result


def _is_grievance_protected(db: Session, grievance_id: str) -> tuple[bool, str | None]:
    if not grievance_id:
        return False, None
    return _build_protection_map(db, {grievance_id}).get(grievance_id, (False, None))


def _sanitize_trace_for_viewer(
    record: dict[str, Any],
    *,
    actor: ActorContext,
    db: Session,
    protection_map: dict[str, tuple[bool, str | None]] | None = None,
) -> dict[str, Any]:
    grievance_id = str(record.get("grievance_id") or "")
    if protection_map is not None:
        is_protected, citizen_id = protection_map.get(grievance_id, (False, None))
    else:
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
    grievance_ids = {str(r.get("grievance_id") or "") for r in records if r.get("grievance_id")}
    protection_map = _build_protection_map(db, grievance_ids)
    return [
        _sanitize_trace_for_viewer(r, actor=actor, db=db, protection_map=protection_map)
        for r in records
    ]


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
