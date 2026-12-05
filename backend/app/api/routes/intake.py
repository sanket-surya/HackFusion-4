"""Intake draft and submission routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import Grievance
from backend.app.db.session import get_db
from backend.app.graph.workflow import (
    resume_or_submit_grievance,
    run_intake_draft_workflow,
    run_voice_intake_draft_workflow,
)
from backend.app.schemas.grievance import (
    CitizenStatusOut,
    GrievanceOut,
    GrievanceSubmitRequest,
)
from backend.app.schemas.intake import (
    IntakeDraftRequest,
    IntakeDraftResponse,
    VoiceIntakeRequest,
    VoiceIntakeResponse,
)
from backend.app.security.auth import ActorContext, get_actor_context
from backend.app.services.grievance_presenter import (
    build_citizen_status_out,
    build_grievance_out,
)

router = APIRouter(prefix="/api", tags=["intake-and-grievances"])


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
    """Transcribe voice complaint inside LangGraph and create a structured draft."""
    return run_voice_intake_draft_workflow(db, payload, settings=get_settings())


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
    return build_citizen_status_out(db, row, actor=actor)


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
    return build_grievance_out(
        db,
        row,
        viewer_role=submit_role,
        retrieved_cases=final_state.get("retrieved_cases", []),
    )
