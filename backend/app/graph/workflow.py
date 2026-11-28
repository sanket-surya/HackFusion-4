"""LangGraph StateGraph compilation with persisted checkpoints & confirmation pause."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import CategoryMaster, DepartmentDirectory, GraphCheckpoint, Grievance
from backend.app.graph.nodes import (
    action_node,
    citizen_confirmation_node,
    duplicate_detection_node,
    human_review_node,
    intake_node,
    policy_gate_node,
    retrieval_node,
    route_after_duplicate,
    route_after_policy,
    routing_node,
    serialize_state_for_checkpoint,
    sla_prediction_node,
    structured_validation_node,
)
from backend.app.graph.state import GrievanceState
from backend.app.observability.langfuse_client import TraceSession
from backend.app.schemas.grievance import GrievanceSubmitRequest
from backend.app.schemas.intake import IntakeDraftRequest, IntakeDraftResponse
from backend.app.services.intake_llm import extract_location_components


def build_draft_graph(session: Session, settings: Settings | None = None) -> Any:
    """Build Stage 1 graph: intake -> structured_validation -> END (pause for confirmation)."""
    builder = StateGraph(GrievanceState)
    builder.add_node("intake_node", lambda s: intake_node(s, session, settings))
    builder.add_node(
        "structured_validation_node", lambda s: structured_validation_node(s, session, settings)
    )
    builder.add_edge(START, "intake_node")
    builder.add_edge("intake_node", "structured_validation_node")
    builder.add_edge("structured_validation_node", END)
    return builder.compile()


def build_submission_graph(session: Session, settings: Settings | None = None) -> Any:
    """Build full post-confirmation LangGraph workflow matching the master architecture."""
    builder = StateGraph(GrievanceState)
    builder.add_node(
        "structured_validation_node", lambda s: structured_validation_node(s, session, settings)
    )
    builder.add_node(
        "citizen_confirmation", lambda s: citizen_confirmation_node(s, session, settings)
    )
    builder.add_node("policy_gate_node", lambda s: policy_gate_node(s, session, settings))
    builder.add_node("human_review_node", lambda s: human_review_node(s, session, settings))
    builder.add_node("retrieval_node", lambda s: retrieval_node(s, session, settings))
    builder.add_node(
        "duplicate_detection_node", lambda s: duplicate_detection_node(s, session, settings)
    )
    builder.add_node("sla_prediction_node", lambda s: sla_prediction_node(s, session, settings))
    builder.add_node("routing_node", lambda s: routing_node(s, session, settings))
    builder.add_node("action_node", lambda s: action_node(s, session, settings))

    builder.add_edge(START, "structured_validation_node")
    builder.add_edge("structured_validation_node", "citizen_confirmation")
    builder.add_edge("citizen_confirmation", "policy_gate_node")
    builder.add_conditional_edges(
        "policy_gate_node",
        route_after_policy,
        {
            "human_review_node": "human_review_node",
            "retrieval_node": "retrieval_node",
        },
    )
    builder.add_edge("human_review_node", END)
    builder.add_edge("retrieval_node", "duplicate_detection_node")
    builder.add_conditional_edges(
        "duplicate_detection_node",
        route_after_duplicate,
        {
            "human_review_node": "human_review_node",
            "sla_prediction_node": "sla_prediction_node",
        },
    )
    builder.add_edge("sla_prediction_node", "routing_node")
    builder.add_edge("routing_node", "action_node")
    builder.add_edge("action_node", END)
    return builder.compile()


def _save_checkpoint(
    session: Session,
    *,
    thread_id: str,
    checkpoint_id: str,
    state: GrievanceState,
    pending_interrupt: str | None,
) -> None:
    """Upsert a graph checkpoint using modern SQLAlchemy 2.0 select() style."""
    existing = session.scalars(
        select(GraphCheckpoint).where(
            GraphCheckpoint.thread_id == thread_id,
            GraphCheckpoint.checkpoint_ns == "",
            GraphCheckpoint.checkpoint_id == checkpoint_id,
        )
    ).one_or_none()
    payload = serialize_state_for_checkpoint(state)
    if existing is None:
        session.add(
            GraphCheckpoint(
                thread_id=thread_id,
                checkpoint_ns="",
                checkpoint_id=checkpoint_id,
                state_json=payload,
                pending_interrupt=pending_interrupt,
            )
        )
    else:
        existing.state_json = payload
        existing.pending_interrupt = pending_interrupt
    session.commit()


def _load_latest_checkpoint(session: Session, thread_id: str) -> GraphCheckpoint | None:
    """Load most recent checkpoint using modern SQLAlchemy 2.0 select() style."""
    return session.scalars(
        select(GraphCheckpoint)
        .where(GraphCheckpoint.thread_id == thread_id)
        .order_by(GraphCheckpoint.updated_at.desc())
        .limit(1)
    ).first()


def run_intake_draft_workflow(
    session: Session,
    request: IntakeDraftRequest,
    *,
    settings: Settings | None = None,
) -> IntakeDraftResponse:
    """Execute intake + structured validation and pause for citizen confirmation."""
    cfg = settings or get_settings()
    thread_id = f"thr-{uuid4().hex[:12]}"
    grievance_id = f"GRV-LIVE-{uuid4().hex[:8].upper()}"

    initial_state: GrievanceState = {
        "thread_id": thread_id,
        "grievance_id": grievance_id,
        "citizen_id": request.citizen_id,
        "original_text": request.complaint_text,
        "language": request.language,
        "location": request.location_hint,
        "taluka": request.taluka_hint,
        "locality": request.locality_hint,
        "citizen_confirmed": False,
        "disputed": False,
        "submission_date": datetime.now(UTC).isoformat(),
        "audit_event_ids": [],
        "errors": [],
        "retrieved_cases": [],
        "possible_duplicates": [],
        "duplicate_score": 0.0,
    }

    trace_session = TraceSession.load_or_create(
        grievance_id=grievance_id,
        settings=cfg,
    )
    initial_state["trace_id"] = trace_session.trace_id
    callbacks = trace_session.langchain_callbacks()

    graph = build_draft_graph(session, cfg)
    out_state: GrievanceState = graph.invoke(
        initial_state,
        config={"callbacks": callbacks, "run_name": "grievance_intake_draft"} if callbacks else {},
    )
    _save_checkpoint(
        session,
        thread_id=thread_id,
        checkpoint_id="draft_awaiting_confirmation",
        state=out_state,
        pending_interrupt="citizen_confirmation",
    )

    cat = (
        session.get(CategoryMaster, out_state["category_id"])
        if out_state.get("category_id")
        else None
    )
    dept = (
        session.get(DepartmentDirectory, cat.responsible_department_id)
        if cat
        else None
    )

    if out_state.get("sensitive") or out_state.get("identity_hiding"):
        policy_preview = (
            "Protected category detected from database policy flags: this case will route to "
            "mandatory human review and will never auto-close."
        )
    elif out_state.get("confidence_level") in {"LOW", "INVALID"}:
        policy_preview = (
            "Low/invalid extraction confidence: after confirmation, this case will route to "
            "mandatory human review."
        )
    else:
        policy_preview = (
            "Eligible for controlled routine evaluation after citizen confirmation "
            "and policy checks."
        )

    from backend.app.policy.confidence import confidence_explanation

    conf_level = out_state.get("confidence_level", "INVALID")
    return IntakeDraftResponse(
        thread_id=thread_id,
        grievance_id=grievance_id,
        original_text=out_state["original_text"],
        language=out_state.get("language", "en"),
        description=out_state.get("description", request.complaint_text),
        category_id=cat.category_id if cat else None,
        category=cat.category if cat else None,
        subcategory=cat.subcategory if cat else None,
        department_id=dept.department_id if dept else None,
        department_name=dept.department_name if dept else None,
        taluka=out_state.get("taluka"),
        locality=out_state.get("locality"),
        location=out_state.get("location"),
        urgency=out_state.get("urgency", "MEDIUM"),
        priority=out_state.get("priority", "MEDIUM"),
        sentiment=out_state.get("sentiment", "CONCERNED"),
        affected_scope=out_state.get("affected_scope", "LOCALITY"),
        missing_information=out_state.get("missing_information", []),
        confidence=out_state.get("confidence"),
        confidence_level=conf_level,  # type: ignore[arg-type]
        confidence_notice=confidence_explanation(out_state.get("confidence"), conf_level),  # type: ignore[arg-type]
        sensitive=bool(out_state.get("sensitive", False)),
        identity_hiding=bool(out_state.get("identity_hiding", False)),
        auto_resolution_allowed=bool(out_state.get("auto_resolution_allowed", False)),
        policy_preview=policy_preview,
        confirmation_required=True,
        llm_mode=out_state.get("llm_mode", "mock_local_structured"),
        trace_id=out_state.get("trace_id"),
    )


def resume_or_submit_grievance(
    session: Session,
    request: GrievanceSubmitRequest,
    *,
    settings: Settings | None = None,
) -> GrievanceState:
    """Resume a paused draft checkpoint (or run intake first) and finish the LangGraph workflow."""
    cfg = settings or get_settings()
    checkpoint = _load_latest_checkpoint(session, request.thread_id) if request.thread_id else None

    if checkpoint is not None:
        if (
            checkpoint.checkpoint_id == "completed"
            and checkpoint.pending_interrupt is None
            and checkpoint.state_json.get("grievance_id")
            and session.get(Grievance, str(checkpoint.state_json["grievance_id"])) is not None
        ):
            # Idempotency guard: prevent duplicate work orders, SLAs, or alerts on retry
            return dict(checkpoint.state_json)  # type: ignore[return-value]
        base_state: GrievanceState = dict(checkpoint.state_json)  # type: ignore[assignment]
        if request.description:
            base_state["description"] = request.description
        if request.category_id:
            base_state["category_id"] = request.category_id
        if request.subcategory:
            base_state["subcategory"] = request.subcategory
        if request.location is not None:
            base_state["location"] = request.location
            if request.taluka is None and request.locality is None:
                parsed_tal, parsed_loc, parsed_fmt = extract_location_components(
                    session, request.location
                )
                if parsed_tal is not None:
                    base_state["taluka"] = parsed_tal
                if parsed_loc is not None:
                    base_state["locality"] = parsed_loc
                if parsed_fmt is not None:
                    base_state["location"] = parsed_fmt
        if request.taluka is not None:
            base_state["taluka"] = request.taluka
        if request.locality is not None:
            base_state["locality"] = request.locality
        if request.urgency:
            base_state["urgency"] = request.urgency
        base_state["citizen_confirmed"] = bool(request.citizen_confirmed)
        base_state["disputed"] = bool(request.disputed)
        if "confidence_override" in request.model_fields_set:
            base_state["confidence_override"] = request.confidence_override
    else:
        if not request.original_text:
            raise ValueError("Either a valid thread_id or original_text must be provided.")
        draft_req = IntakeDraftRequest(
            complaint_text=request.original_text,
            language=request.language,
            location_hint=request.location,
            taluka_hint=request.taluka,
            locality_hint=request.locality,
            citizen_id=request.citizen_id,
        )
        draft_resp = run_intake_draft_workflow(session, draft_req, settings=cfg)
        ckpt2 = _load_latest_checkpoint(session, draft_resp.thread_id)
        base_state = dict(ckpt2.state_json) if ckpt2 else {}  # type: ignore[assignment]
        if request.category_id:
            base_state["category_id"] = request.category_id
        if request.description:
            base_state["description"] = request.description
        if request.location is not None:
            base_state["location"] = request.location
        base_state["citizen_confirmed"] = bool(request.citizen_confirmed)
        base_state["disputed"] = bool(request.disputed)
        if "confidence_override" in request.model_fields_set:
            base_state["confidence_override"] = request.confidence_override

    trace_session = TraceSession.load_or_create(
        grievance_id=base_state["grievance_id"],
        trace_id=base_state.get("trace_id"),
        settings=cfg,
    )
    callbacks = trace_session.langchain_callbacks()

    graph = build_submission_graph(session, cfg)
    final_state: GrievanceState = graph.invoke(
        base_state,
        config=(
            {"callbacks": callbacks, "run_name": "grievance_policy_submission"}
            if callbacks
            else {}
        ),
    )
    _save_checkpoint(
        session,
        thread_id=final_state["thread_id"],
        checkpoint_id="completed",
        state=final_state,
        pending_interrupt=None,
    )
    return final_state
