"""Unified REST API endpoints for all seven Sutra AI Extensions (01-07)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import (
    ActorContext,
    get_actor_context,
    get_actor_db,
    get_db,
    require_admin,
    require_officer,
)
from backend.app.config import get_settings
from backend.app.db.models import CitizenFollowup, EvidenceVerification, SecurityEvent
from backend.app.schemas.grievance import GrievanceSubmitRequest
from backend.app.services.ext_analytics_escalation import (
    ESCALATION_TIER_CONFIG,
    compute_recurring_analytics,
    escalate_grievance_tier,
    list_escalations,
    reopen_grievance,
)
from backend.app.services.ext_evidence_offline import (
    create_citizen_followup,
    record_citizen_response,
    sweep_silent_citizens,
    sync_offline_grievance,
    verify_grievance_evidence,
)
from backend.app.services.ext_policies_security import (
    activate_policy_snapshot,
    evaluate_policy_snapshot,
    list_policy_snapshots,
    validate_tool_permission,
)
from backend.app.services.ext_task_dag import (
    add_dependency,
    complete_task,
    create_task,
    get_grievance_dag,
)
from backend.app.services.policy_loader import validate_invalid_v3_suite

router = APIRouter(prefix="/api/extensions", tags=["extensions"])


# ---------- Request Schemas ----------


class ToolCheckRequest(BaseModel):
    tool_name: str = Field(..., min_length=2, max_length=80)
    prompt_text: str | None = Field(default=None, max_length=2000)


class TaskCreateRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    department_id: str = Field(..., min_length=2, max_length=16)
    assigned_to: str | None = Field(default=None, max_length=128)
    notes: str = Field(default="")


class TaskDependencyRequest(BaseModel):
    task_id: str
    depends_on_task_id: str


class TaskCompleteRequest(BaseModel):
    notes: str = Field(default="")


class EvidenceReviewRequest(BaseModel):
    verdict: str = Field(..., max_length=32)
    review_note: str = Field(..., min_length=2, max_length=500)


class OfflineSyncRequest(BaseModel):
    client_request_id: str = Field(..., min_length=4, max_length=128)
    grievance: GrievanceSubmitRequest


class FollowupCreateRequest(BaseModel):
    timeout_hours: int = Field(default=72, ge=1, le=720)


class CitizenResponseRequest(BaseModel):
    response_text: str = Field(..., min_length=1, max_length=2000)


class EscalateRequest(BaseModel):
    reason: str = Field(..., min_length=2, max_length=1000)
    target_tier: int | None = Field(default=None, ge=1, le=3)


# ---------- Ext 01: Policy Snapshots (V1-V4) ----------


@router.get("/policies")
def get_policies(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = list_policy_snapshots(db)
    return [
        {
            "version": s.version,
            "label": s.label,
            "description": s.description,
            "rules_json": s.rules_json,
            "is_active": s.is_active,
            "activated_by": s.activated_by,
            "activated_at": s.activated_at,
        }
        for s in rows
    ]


@router.get("/policies/evaluate")
def eval_policy(
    category_id: str | None = Query(default=None),
    taluka: str | None = Query(default=None),
    confidence: float | None = Query(default=None),
    version: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return evaluate_policy_snapshot(
            db,
            category_id=category_id,
            taluka=taluka,
            confidence=confidence,
            version=version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/policies/validate-invalid-suite")
def validate_bad_policy_suite() -> list[dict[str, Any]]:
    """Run strict policy validator across all 4 supplied invalid_V3 negative-test CSVs."""
    return validate_invalid_v3_suite()


@router.post("/policies/{version}/activate")
def activate_policy(
    version: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_admin(actor)
    try:
        snap = activate_policy_snapshot(
            db, version=version, actor=actor, action_label="POLICY_SNAPSHOT_ACTIVATED"
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "version": snap.version,
        "label": snap.label,
        "is_active": snap.is_active,
        "activated_by": snap.activated_by,
        "activated_at": snap.activated_at,
    }


@router.post("/policies/{version}/rollback")
def rollback_policy(
    version: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_admin(actor)
    try:
        snap = activate_policy_snapshot(
            db, version=version, actor=actor, action_label="POLICY_SNAPSHOT_ROLLBACK"
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "version": snap.version,
        "label": snap.label,
        "is_active": snap.is_active,
        "activated_by": snap.activated_by,
        "activated_at": snap.activated_at,
    }


# ---------- Ext 02: Prompt-Injection & Security Events ----------


@router.get("/security-events")
def list_security_events(
    limit: int = Query(default=50, ge=1, le=200),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[dict[str, Any]]:
    require_officer(actor)
    rows = db.scalars(
        select(SecurityEvent).order_by(SecurityEvent.created_at.desc()).limit(limit)
    ).all()
    return [
        {
            "id": r.id,
            "event_type": r.event_type,
            "severity": r.severity,
            "actor_user_id": r.actor_user_id,
            "actor_role": r.actor_role,
            "grievance_id": r.grievance_id,
            "triggers": r.triggers_json,
            "action_taken": r.action_taken,
            "summary": r.summary,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.post("/tool-check")
def check_tool_permission(
    payload: ToolCheckRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    return validate_tool_permission(
        db, actor=actor, tool_name=payload.tool_name, prompt_text=payload.prompt_text
    )


# ---------- Ext 03: Multi-Department Task DAGs & Loop Detection ----------


@router.get("/grievances/{grievance_id}/tasks")
def get_tasks(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor, allow_basic=True)
    return get_grievance_dag(db, grievance_id)


@router.post("/grievances/{grievance_id}/tasks", status_code=201)
def create_grievance_task(
    grievance_id: str,
    payload: TaskCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor)
    try:
        t = create_task(
            db,
            grievance_id=grievance_id,
            title=payload.title,
            department_id=payload.department_id,
            actor=actor,
            assigned_to=payload.assigned_to,
            notes=payload.notes,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "task_id": t.task_id,
        "grievance_id": t.grievance_id,
        "title": t.title,
        "department_id": t.department_id,
        "status": t.status,
    }


@router.post("/grievances/{grievance_id}/task-dependencies", status_code=201)
def create_task_dependency(
    grievance_id: str,
    payload: TaskDependencyRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor)
    try:
        edge = add_dependency(
            db,
            grievance_id=grievance_id,
            task_id=payload.task_id,
            depends_on_task_id=payload.depends_on_task_id,
            actor=actor,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "id": edge.id,
        "task_id": edge.task_id,
        "depends_on_task_id": edge.depends_on_task_id,
    }


@router.post("/tasks/{task_id}/complete")
def finish_task(
    task_id: str,
    payload: TaskCompleteRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor)
    try:
        return complete_task(db, task_id=task_id, actor=actor, notes=payload.notes)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ---------- Ext 04: Before/After Evidence Verification ----------


@router.post("/grievances/{grievance_id}/verify-evidence", status_code=201)
def run_evidence_verification(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor)
    try:
        v = verify_grievance_evidence(db, grievance_id=grievance_id, actor=actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "id": v.id,
        "grievance_id": v.grievance_id,
        "before_attachment_id": v.before_attachment_id,
        "after_attachment_id": v.after_attachment_id,
        "sha256_duplicate": v.sha256_duplicate,
        "perceptual_duplicate": v.perceptual_duplicate,
        "gps_distance_km": v.gps_distance_km,
        "exif_warning": v.exif_warning,
        "flags": v.flags_json,
        "verdict": v.verdict,
        "created_at": v.created_at,
    }


@router.get("/grievances/{grievance_id}/evidence-verifications")
def list_evidence_verifications(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[dict[str, Any]]:
    require_officer(actor, allow_basic=True)
    rows = db.scalars(
        select(EvidenceVerification)
        .where(EvidenceVerification.grievance_id == grievance_id)
        .order_by(EvidenceVerification.created_at.desc())
    ).all()
    return [
        {
            "id": v.id,
            "grievance_id": v.grievance_id,
            "before_attachment_id": v.before_attachment_id,
            "after_attachment_id": v.after_attachment_id,
            "sha256_duplicate": v.sha256_duplicate,
            "perceptual_duplicate": v.perceptual_duplicate,
            "gps_distance_km": v.gps_distance_km,
            "exif_warning": v.exif_warning,
            "flags": v.flags_json,
            "verdict": v.verdict,
            "reviewed_by": v.reviewed_by,
            "review_note": v.review_note,
            "created_at": v.created_at,
        }
        for v in rows
    ]


@router.post("/evidence-verifications/{ver_id}/review")
def review_evidence_verification(
    ver_id: str,
    payload: EvidenceReviewRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor)
    ver = db.get(EvidenceVerification, ver_id)
    if ver is None:
        raise HTTPException(status_code=404, detail="Evidence verification record not found.")
    verdict = payload.verdict.strip().upper()
    if verdict not in {"VERIFIED", "REJECTED", "NEEDS_HUMAN_REVIEW", "SUSPICIOUS"}:
        raise HTTPException(status_code=400, detail="Invalid verdict.")
    ver.verdict = verdict
    ver.reviewed_by = actor.user_id
    ver.review_note = payload.review_note.strip()
    db.commit()
    return {"id": ver.id, "verdict": ver.verdict, "reviewed_by": ver.reviewed_by}


# ---------- Ext 05: Offline Sync & Silent-Citizen Tracking ----------


@router.post("/offline-sync")
def offline_sync(
    payload: OfflineSyncRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    try:
        return sync_offline_grievance(
            db,
            client_request_id=payload.client_request_id,
            payload=payload.grievance,
            actor=actor,
            settings=get_settings(),
        )
    except (PermissionError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/grievances/{grievance_id}/followup", status_code=201)
def open_followup(
    grievance_id: str,
    payload: FollowupCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor)
    try:
        fu = create_citizen_followup(
            db, grievance_id=grievance_id, timeout_hours=payload.timeout_hours
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "id": fu.id,
        "grievance_id": fu.grievance_id,
        "status": fu.status,
        "timeout_at": fu.timeout_at,
    }


@router.get("/followups")
def list_followups(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[dict[str, Any]]:
    stmt = select(CitizenFollowup)
    if actor.role == "citizen":
        stmt = stmt.where(CitizenFollowup.citizen_id == actor.user_id)
    rows = db.scalars(stmt.order_by(CitizenFollowup.created_at.desc()).limit(100)).all()
    return [
        {
            "id": f.id,
            "grievance_id": f.grievance_id,
            "status": f.status,
            "reminder_count": f.reminder_count,
            "timeout_at": f.timeout_at,
            "response_text": f.response_text,
            "responded_at": f.responded_at,
        }
        for f in rows
    ]


@router.post("/grievances/{grievance_id}/citizen-response")
def submit_citizen_response(
    grievance_id: str,
    payload: CitizenResponseRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    try:
        fu = record_citizen_response(
            db,
            grievance_id=grievance_id,
            response_text=payload.response_text,
            actor=actor,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"id": fu.id, "grievance_id": fu.grievance_id, "status": fu.status}


@router.post("/silent-citizens/sweep")
def run_silent_sweep(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor)
    return sweep_silent_citizens(db, actor=actor, settings=get_settings())


# ---------- Ext 06: Recurring Root-Cause Analytics ----------


@router.get("/analytics/recurring")
def get_recurring_analytics(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor, allow_basic=True)
    return compute_recurring_analytics(db)


# ---------- Ext 07: Multi-Tier Escalation & Reopening ----------


@router.get("/escalation-tiers")
def get_escalation_tier_config() -> dict[int, dict[str, Any]]:
    return ESCALATION_TIER_CONFIG


@router.get("/grievances/{grievance_id}/escalations")
def get_grievance_escalations(
    grievance_id: str,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[dict[str, Any]]:
    _ = actor
    return list_escalations(db, grievance_id)


@router.post("/grievances/{grievance_id}/escalate", status_code=201)
def escalate_grievance(
    grievance_id: str,
    payload: EscalateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    require_officer(actor)
    try:
        row = escalate_grievance_tier(
            db,
            grievance_id=grievance_id,
            reason=payload.reason,
            actor=actor,
            target_tier=payload.target_tier,
            settings=get_settings(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "id": row.id,
        "grievance_id": row.grievance_id,
        "tier_level": row.tier_level,
        "tier_label": row.tier_label,
        "escalated_to_role": row.escalated_to_role,
        "previous_status": row.previous_status,
        "deadline_at": row.deadline_at,
    }


@router.post("/grievances/{grievance_id}/reopen", status_code=201)
def reopen_disputed_grievance(
    grievance_id: str,
    payload: EscalateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    try:
        row = reopen_grievance(
            db,
            grievance_id=grievance_id,
            reason=payload.reason,
            actor=actor,
            settings=get_settings(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {
        "id": row.id,
        "grievance_id": row.grievance_id,
        "tier_level": row.tier_level,
        "tier_label": row.tier_label,
        "previous_status": row.previous_status,
        "deadline_at": row.deadline_at,
    }
