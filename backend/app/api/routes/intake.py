"""Intake draft and submission routes."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import (
    AuditLog,
    CategoryMaster,
    Grievance,
    GrievanceDuplicate,
    GrievanceHistory,
    SlaPrediction,
    WorkOrder,
)
from backend.app.db.session import get_db
from backend.app.graph.workflow import resume_or_submit_grievance, run_intake_draft_workflow
from backend.app.schemas.grievance import (
    CitizenStatusOut,
    DuplicateMatchOut,
    GrievanceOut,
    GrievanceSubmitRequest,
    PolicyReceiptOut,
    RetrievedCaseOut,
    TimelineStepOut,
    WorkOrderOut,
)
from backend.app.schemas.intake import (
    IntakeDraftRequest,
    IntakeDraftResponse,
    VoiceIntakeRequest,
    VoiceIntakeResponse,
)
from backend.app.security.auth import ActorContext, can_view_sensitive, get_actor_context
from backend.app.services.intake_llm import transcribe_voice_complaint
from backend.app.services.redaction import REDACTED_TEXT, redact_grievance_text, redact_location
from backend.app.services.sla import compute_category_sla

router = APIRouter(prefix="/api", tags=["intake-and-grievances"])


def _build_policy_receipt(
    row: Grievance,
    *,
    cat: CategoryMaster | None,
    hist_total: int,
    hist_closed: int,
    redacted: bool,
    evidence_count: int,
) -> PolicyReceiptOut:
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
        precedent_summary = (
            f"Matched {evidence_count} supporting case(s); synthetic history holds {hist_total} "
            f"record(s) in category {row.category_id or 'N/A'} ({hist_closed} closed). "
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


def _assemble_grievance_out(
    row: Grievance,
    *,
    viewer_role: str,
    cat: CategoryMaster | None,
    dups: Sequence[GrievanceDuplicate],
    wos: Sequence[WorkOrder],
    hist_total: int,
    hist_closed: int,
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
        for d in ([] if redacted else dups)
    ]
    max_dup = 0.0 if redacted else max((d.duplicate_score for d in dup_outs), default=0.0)
    evidence = [] if redacted else [RetrievedCaseOut(**item) for item in (retrieved_cases or [])]
    wo_outs = [
        WorkOrderOut(
            work_order_id=w.work_order_id,
            grievance_id=w.grievance_id,
            department_id=w.department_id,
            assignee=w.assignee,
            is_simulated=w.is_simulated,
            status=w.status,
            summary=REDACTED_TEXT if redacted else w.summary,
            created_by=w.created_by,
            created_at=w.created_at,
        )
        for w in wos
    ]

    receipt = _build_policy_receipt(
        row,
        cat=cat,
        hist_total=hist_total,
        hist_closed=hist_closed,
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


def _build_grievance_out_batch(
    session: Session,
    rows: Sequence[Grievance],
    *,
    viewer_role: str = "citizen",
) -> list[GrievanceOut]:
    """Batch-build GrievanceOut responses without N+1 queries."""
    if not rows:
        return []
    gids = {r.grievance_id for r in rows}
    cat_ids = {r.category_id for r in rows if r.category_id}

    cats_by_id = (
        {
            c.category_id: c
            for c in session.scalars(
                select(CategoryMaster).where(CategoryMaster.category_id.in_(cat_ids))
            ).all()
        }
        if cat_ids
        else {}
    )
    dups_by_gid: dict[str, list[GrievanceDuplicate]] = defaultdict(list)
    for d in session.scalars(
        select(GrievanceDuplicate).where(GrievanceDuplicate.new_grievance_id.in_(gids))
    ).all():
        dups_by_gid[d.new_grievance_id].append(d)

    wos_by_gid: dict[str, list[WorkOrder]] = defaultdict(list)
    for w in session.scalars(select(WorkOrder).where(WorkOrder.grievance_id.in_(gids))).all():
        wos_by_gid[w.grievance_id].append(w)

    hist_counts: dict[str, tuple[int, int]] = {}
    if cat_ids:
        for cid, total_c, closed_c in session.execute(
            select(
                GrievanceHistory.category_id,
                func.count(GrievanceHistory.grievance_id),
                func.sum(case((GrievanceHistory.status == "Closed", 1), else_=0)),
            )
            .where(GrievanceHistory.category_id.in_(cat_ids))
            .group_by(GrievanceHistory.category_id)
        ).all():
            hist_counts[str(cid)] = (int(total_c or 0), int(closed_c or 0))

    return [
        _assemble_grievance_out(
            r,
            viewer_role=viewer_role,
            cat=cats_by_id.get(r.category_id) if r.category_id else None,
            dups=dups_by_gid[r.grievance_id],
            wos=wos_by_gid[r.grievance_id],
            hist_total=hist_counts.get(r.category_id or "", (0, 0))[0],
            hist_closed=hist_counts.get(r.category_id or "", (0, 0))[1],
        )
        for r in rows
    ]


def _build_grievance_out(
    session: Session,
    row: Grievance,
    *,
    viewer_role: str = "citizen",
    retrieved_cases: list[dict[str, Any]] | None = None,
) -> GrievanceOut:
    cat = session.get(CategoryMaster, row.category_id) if row.category_id else None
    dups = session.scalars(
        select(GrievanceDuplicate).where(GrievanceDuplicate.new_grievance_id == row.grievance_id)
    ).all()
    wos = session.scalars(
        select(WorkOrder).where(WorkOrder.grievance_id == row.grievance_id)
    ).all()
    hist_total, hist_closed = (0, 0)
    if row.category_id:
        counts_row = session.execute(
            select(
                func.count(GrievanceHistory.grievance_id),
                func.sum(case((GrievanceHistory.status == "Closed", 1), else_=0)),
            ).where(GrievanceHistory.category_id == row.category_id)
        ).one()
        hist_total = int(counts_row[0] or 0)
        hist_closed = int(counts_row[1] or 0)

    return _assemble_grievance_out(
        row,
        viewer_role=viewer_role,
        cat=cat,
        dups=dups,
        wos=wos,
        hist_total=hist_total,
        hist_closed=hist_closed,
        retrieved_cases=retrieved_cases,
    )


@router.post("/intake/draft", response_model=IntakeDraftResponse)
def create_intake_draft(
    payload: IntakeDraftRequest,
    db: Session = Depends(get_db),
) -> IntakeDraftResponse:
    """Create a structured grievance draft and pause for mandatory citizen confirmation."""
    return run_intake_draft_workflow(db, payload, settings=get_settings())


@router.post("/intake/voice", response_model=VoiceIntakeResponse)
def create_voice_intake_draft(
    payload: VoiceIntakeRequest,
    db: Session = Depends(get_db),
) -> VoiceIntakeResponse:
    """Transcribe voice complaint (mock or Gemini audio) and create a structured draft."""
    cfg = get_settings()
    transcribed_text, detected_lang, transcription_mode = transcribe_voice_complaint(
        audio_base64=payload.audio_base64,
        audio_filename=payload.audio_filename,
        mime_type=payload.mime_type,
        transcript_override=payload.transcript_override,
        language=payload.language,
        settings=cfg,
    )
    draft_req = IntakeDraftRequest(
        complaint_text=transcribed_text,
        language=detected_lang,
        location_hint=payload.location_hint,
        taluka_hint=payload.taluka_hint,
        locality_hint=payload.locality_hint,
        citizen_id=payload.citizen_id,
    )
    draft = run_intake_draft_workflow(db, draft_req, settings=cfg)
    return VoiceIntakeResponse(
        **draft.model_dump(),
        transcribed_text=transcribed_text,
        transcription_mode=transcription_mode,
        audio_filename=payload.audio_filename,
    )


@router.get("/intake/status/{grievance_id}", response_model=CitizenStatusOut)
def get_citizen_grievance_status(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
) -> CitizenStatusOut:
    """Return citizen-facing status, SLA countdown, work orders, and audit timeline."""
    row = db.get(Grievance, grievance_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Grievance {grievance_id} not found.")

    is_protected = row.sensitive or row.identity_hiding
    redacted = bool(is_protected and not can_view_sensitive(actor, citizen_id=row.citizen_id))

    wos = db.scalars(
        select(WorkOrder).where(WorkOrder.grievance_id == grievance_id)
    ).all()
    sla_row = db.scalars(
        select(SlaPrediction)
        .where(SlaPrediction.grievance_id == grievance_id)
        .order_by(SlaPrediction.computed_at.desc())
    ).first()

    due_date = sla_row.due_date if sla_row else row.due_date
    remaining_days = sla_row.remaining_days if sla_row else None
    sla_risk = sla_row.sla_risk if sla_row else row.sla_risk
    sla_days = sla_row.sla_days if sla_row else row.sla_days
    if due_date is None and row.category_id:
        computed = compute_category_sla(
            db,
            category_id=row.category_id,
            submission_date=row.submission_date or datetime.now(UTC),
            fallback_sla_days=int(row.sla_days or 5),
        )
        sla_days = computed["sla_days"]
        due_date = computed["due_date"]
        remaining_days = computed["remaining_days"]
        sla_risk = computed["sla_risk"]

    events = db.scalars(
        select(AuditLog)
        .where(AuditLog.grievance_id == grievance_id)
        .order_by(AuditLog.timestamp.asc())
    ).all()
    timeline = [
        TimelineStepOut(
            event_id=e.event_id,
            action=e.action,
            actor_type=e.actor_type,
            summary=REDACTED_TEXT if redacted else e.output_summary,
            policy_result=e.policy_result,
            timestamp=e.timestamp,
        )
        for e in events
    ]

    return CitizenStatusOut(
        grievance_id=row.grievance_id,
        status=row.status,
        category_id=row.category_id,
        subcategory=row.subcategory,
        department_id=row.department_id,
        department_assigned=row.department_assigned,
        human_review_required=row.human_review_required,
        work_order_created=row.work_order_created,
        work_order_ids=[w.work_order_id for w in wos],
        sla_days=sla_days,
        sla_risk=sla_risk,
        due_date=due_date,
        remaining_days=remaining_days,
        estimated_resolution_date=due_date,
        redacted_for_viewer=redacted,
        timeline=timeline,
    )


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
