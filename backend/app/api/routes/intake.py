"""Intake draft and submission routes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import (
    CategoryMaster,
    Grievance,
    GrievanceDuplicate,
    GrievanceHistory,
    WorkOrder,
)
from backend.app.db.session import get_db
from backend.app.graph.workflow import resume_or_submit_grievance, run_intake_draft_workflow
from backend.app.schemas.grievance import (
    DuplicateMatchOut,
    GrievanceOut,
    GrievanceSubmitRequest,
    PolicyReceiptOut,
    RetrievedCaseOut,
    WorkOrderOut,
)
from backend.app.schemas.intake import IntakeDraftRequest, IntakeDraftResponse
from backend.app.security.auth import ActorContext, get_actor_context
from backend.app.services.redaction import redact_grievance_text, redact_location

router = APIRouter(prefix="/api", tags=["intake-and-grievances"])


def _build_policy_receipt(
    session: Session,
    row: Grievance,
    *,
    redacted: bool,
    evidence_count: int,
) -> PolicyReceiptOut:
    cat = session.get(CategoryMaster, row.category_id) if row.category_id else None
    rules_triggered = [row.policy_decision, f"CONFIDENCE_{row.confidence_level}"]
    if row.sensitive:
        rules_triggered.append("SENSITIVE_FLAG_HUMAN_REVIEW")
    if row.identity_hiding:
        rules_triggered.append("IDENTITY_HIDING_PUBLIC_REDACTION")
    if row.disputed:
        rules_triggered.append("CITIZEN_DISPUTE_ESCALATION")
    if row.work_order_created:
        rules_triggered.append("SIMULATED_WORK_ORDER_AUTHORIZED")

    if redacted:
        precedent_summary = (
            "Precedent details withheld in public view for sensitive/identity-hidden protection."
        )
    else:
        hist_count = 0
        resolved_count = 0
        if row.category_id:
            hist_count = (
                session.scalar(
                    select(func.count())
                    .select_from(GrievanceHistory)
                    .where(GrievanceHistory.category_id == row.category_id)
                )
                or 0
            )
            resolved_count = (
                session.scalar(
                    select(func.count())
                    .select_from(GrievanceHistory)
                    .where(
                        GrievanceHistory.category_id == row.category_id,
                        GrievanceHistory.status == "Closed",
                    )
                )
                or 0
            )
        precedent_summary = (
            f"Matched {evidence_count} supporting case(s); synthetic history holds {hist_count} "
            f"record(s) in category {row.category_id or 'N/A'} ({resolved_count} closed). "
            "Supporting evidence only, not a factual ruling."
        )

    return PolicyReceiptOut(
        category_flags={
            "category_id": row.category_id,
            "sensitive": row.sensitive,
            "identity_hiding": row.identity_hiding,
            "auto_resolution_allowed": (
                bool(cat.auto_resolution_allowed) if cat else row.auto_resolution_allowed
            ),
            "sla_days": cat.sla_days if cat else row.sla_days,
        },
        rules_triggered=rules_triggered,
        precedent_summary=precedent_summary,
    )


def _build_grievance_out(
    session: Session,
    row: Grievance,
    *,
    viewer_role: str = "citizen",
    retrieved_cases: list[dict[str, Any]] | None = None,
) -> GrievanceOut:
    role = viewer_role.strip().lower()
    effective_role = "officer" if role in {"officer", "admin", "citizen_owner"} else role
    orig_text, redacted = redact_grievance_text(
        row.original_text,
        sensitive=row.sensitive,
        identity_hiding=row.identity_hiding,
        viewer_role=effective_role,
    )
    desc_text, _ = redact_grievance_text(
        row.description,
        sensitive=row.sensitive,
        identity_hiding=row.identity_hiding,
        viewer_role=effective_role,
    )
    loc_text = redact_location(
        row.location,
        sensitive=row.sensitive,
        identity_hiding=row.identity_hiding,
        viewer_role=effective_role,
    )

    dups = session.scalars(
        select(GrievanceDuplicate).where(GrievanceDuplicate.new_grievance_id == row.grievance_id)
    ).all()
    wos = session.scalars(
        select(WorkOrder).where(WorkOrder.grievance_id == row.grievance_id)
    ).all()

    dup_outs = [
        DuplicateMatchOut(
            id=d.id,
            new_grievance_id=d.new_grievance_id,
            related_grievance_id=d.related_grievance_id,
            related_source_type=d.related_source_type,
            duplicate_score=d.duplicate_score,
            text_similarity=d.text_similarity,
            location_similarity=d.location_similarity,
            time_proximity=d.time_proximity,
            alert_level=d.alert_level,
            review_status=d.review_status,
            note=d.note,
        )
        for d in dups
    ]
    max_dup = max((d.duplicate_score for d in dup_outs), default=0.0)
    evidence = [RetrievedCaseOut(**item) for item in (retrieved_cases or [])]
    wo_outs = [
        WorkOrderOut(
            work_order_id=w.work_order_id,
            grievance_id=w.grievance_id,
            department_id=w.department_id,
            assignee=w.assignee,
            is_simulated=w.is_simulated,
            status=w.status,
            summary=w.summary,
            created_by=w.created_by,
            created_at=w.created_at,
        )
        for w in wos
    ]

    receipt = _build_policy_receipt(
        session,
        row,
        redacted=redacted,
        evidence_count=len(evidence) or len(row.retrieved_evidence_snapshot or []),
    )

    return GrievanceOut(
        grievance_id=row.grievance_id,
        citizen_id=row.citizen_id,
        original_text=orig_text,
        language=row.language,
        description=desc_text,
        category_id=row.category_id,
        subcategory=row.subcategory,
        department_id=row.department_id,
        taluka=None if redacted else row.taluka,
        locality=None if redacted else row.locality,
        location=loc_text,
        urgency=row.urgency,
        priority=row.priority,
        sentiment=row.sentiment,
        affected_scope=row.affected_scope,
        confidence=row.confidence,
        confidence_level=row.confidence_level,
        missing_information=row.missing_information or [],
        sensitive=row.sensitive,
        identity_hiding=row.identity_hiding,
        auto_resolution_allowed=row.auto_resolution_allowed,
        policy_decision=row.policy_decision,
        policy_reason=row.policy_reason,
        human_review_required=row.human_review_required,
        citizen_confirmed=row.citizen_confirmed,
        disputed=row.disputed,
        department_assigned=row.department_assigned,
        work_order_created=row.work_order_created,
        sla_days=row.sla_days,
        submission_date=row.submission_date or datetime.now(UTC),
        due_date=row.due_date,
        sla_risk=row.sla_risk,
        status=row.status,
        audit_event_ids=row.audit_event_ids or [],
        trace_id=row.trace_id,
        thread_id=row.thread_id,
        data_origin=row.data_origin,
        redacted_for_viewer=redacted,
        retrieved_cases=evidence,
        possible_duplicates=dup_outs,
        duplicate_score=max_dup,
        work_orders=wo_outs,
        policy_receipt=receipt,
    )


@router.post("/intake/draft", response_model=IntakeDraftResponse)
def create_intake_draft(
    payload: IntakeDraftRequest,
    db: Session = Depends(get_db),
) -> IntakeDraftResponse:
    """Create a structured grievance draft and pause for mandatory citizen confirmation."""
    return run_intake_draft_workflow(db, payload, settings=get_settings())


@router.post("/grievances", response_model=GrievanceOut)
def submit_grievance(
    payload: GrievanceSubmitRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> GrievanceOut:
    """Confirm and submit grievance through LangGraph policy, RAG, duplicate, SLA, and actions."""
    try:
        final_state = resume_or_submit_grievance(db, payload, settings=get_settings())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    row = db.get(Grievance, final_state["grievance_id"])
    if row is None:
        raise HTTPException(status_code=500, detail="Grievance state failed to persist.")

    submit_role = "citizen_owner" if actor.role == "citizen" else actor.role
    return _build_grievance_out(
        db,
        row,
        viewer_role=submit_role,
        retrieved_cases=final_state.get("retrieved_cases", []),
    )
