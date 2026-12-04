"""Unified LangGraph StateGraph with SQL-backed interrupt()/Command(resume=...) HITL."""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.checkpointer import SqlAlchemyCheckpointSaver
from backend.app.db.models import CategoryMaster, DepartmentDirectory, Grievance
from backend.app.db.session import get_engine
from backend.app.graph.nodes import (
    action_node,
    citizen_confirmation_node,
    duplicate_detection_node,
    human_review_node,
    intake_node,
    persist_and_finalize_node,
    policy_gate_node,
    retrieval_node,
    route_after_enrichment,
    routing_node,
    sla_prediction_node,
    structured_validation_node,
)
from backend.app.graph.state import GrievanceState
from backend.app.observability.langfuse_client import TraceSession
from backend.app.policy.confidence import confidence_explanation
from backend.app.schemas.grievance import GrievanceSubmitRequest
from backend.app.schemas.intake import IntakeDraftRequest, IntakeDraftResponse


def build_grievance_graph(
    session: Session | None = None,
    settings: Settings | None = None,
    *,
    checkpointer: SqlAlchemyCheckpointSaver | None = None,
) -> Any:
    """Compile the single unified LangGraph workflow with native interrupt() pause/resume."""
    saver = checkpointer or SqlAlchemyCheckpointSaver(
        session if session is not None else get_engine(settings)
    )
    builder = StateGraph(GrievanceState)
    node_specs = [
        ("intake_node", intake_node),
        ("structured_validation_node", structured_validation_node),
        ("citizen_confirmation", citizen_confirmation_node),
        ("policy_gate_node", policy_gate_node),
        ("retrieval_node", retrieval_node),
        ("duplicate_detection_node", duplicate_detection_node),
        ("sla_prediction_node", sla_prediction_node),
        ("human_review_node", human_review_node),
        ("routing_node", routing_node),
        ("action_node", action_node),
        ("persist_and_finalize_node", persist_and_finalize_node),
    ]
    for node_name, node_fn in node_specs:
        bound = (
            node_fn
            if session is None and settings is None
            else partial(node_fn, session=session, settings=settings)
        )
        builder.add_node(node_name, bound)

    builder.add_edge(START, "intake_node")
    builder.add_edge("intake_node", "structured_validation_node")
    builder.add_edge("structured_validation_node", "citizen_confirmation")
    builder.add_edge("citizen_confirmation", "policy_gate_node")
    builder.add_edge("policy_gate_node", "retrieval_node")
    builder.add_edge("retrieval_node", "duplicate_detection_node")
    builder.add_edge("duplicate_detection_node", "sla_prediction_node")
    builder.add_conditional_edges(
        "sla_prediction_node",
        route_after_enrichment,
        {
            "human_review_node": "human_review_node",
            "routing_node": "routing_node",
        },
    )
    builder.add_edge("routing_node", "action_node")
    builder.add_edge("human_review_node", "persist_and_finalize_node")
    builder.add_edge("action_node", "persist_and_finalize_node")
    builder.add_edge("persist_and_finalize_node", END)
    return builder.compile(checkpointer=saver)


def _grievance_row_to_state(session: Session, row: Grievance) -> GrievanceState:
    return {
        "thread_id": row.thread_id or "",
        "grievance_id": row.grievance_id,
        "citizen_id": row.citizen_id,
        "original_text": row.original_text,
        "language": row.language,
        "description": row.description,
        "category_id": row.category_id,
        "subcategory": row.subcategory,
        "department_id": row.department_id,
        "taluka": row.taluka,
        "locality": row.locality,
        "location": row.location,
        "urgency": row.urgency,
        "priority": row.priority,
        "sentiment": row.sentiment,
        "affected_scope": row.affected_scope,
        "confidence": row.confidence,
        "confidence_level": row.confidence_level,
        "missing_information": list(row.missing_information or []),
        "sensitive": row.sensitive,
        "identity_hiding": row.identity_hiding,
        "auto_resolution_allowed": row.auto_resolution_allowed,
        "policy_decision": row.policy_decision,
        "policy_reason": row.policy_reason,
        "human_review_required": row.human_review_required,
        "citizen_confirmed": row.citizen_confirmed,
        "disputed": row.disputed,
        "department_assigned": row.department_assigned,
        "work_order_created": row.work_order_created,
        "sla_days": row.sla_days,
        "submission_date": (row.submission_date or datetime.now(UTC)).isoformat(),
        "due_date": row.due_date.isoformat() if row.due_date else None,
        "sla_risk": row.sla_risk,
        "status": row.status,
        "audit_event_ids": list(row.audit_event_ids or []),
        "retrieved_cases": [],
        "trace_id": row.trace_id or "",
        "errors": [],
        "possible_duplicates": [],
        "duplicate_score": 0.0,
    }


def run_intake_draft_workflow(
    session: Session,
    request: IntakeDraftRequest,
    *,
    settings: Settings | None = None,
) -> IntakeDraftResponse:
    """Execute Stage 1 intake + validation and pause via interrupt() for citizen confirmation."""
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

    graph = build_grievance_graph(session, cfg)
    config: dict[str, Any] = {
        "configurable": {
            "thread_id": thread_id,
            "db_session": session,
            "settings": cfg,
        },
        "run_name": "grievance_intake_draft",
    }
    if callbacks:
        config["callbacks"] = callbacks

    graph.invoke(initial_state, config=config)
    session.commit()

    snap = graph.get_state(config)
    out_state: GrievanceState = dict(snap.values)  # type: ignore[assignment]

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
    """Resume interrupted draft via Command(resume=...) or run intake first, then finish."""
    cfg = settings or get_settings()
    thread_id = request.thread_id

    saver = SqlAlchemyCheckpointSaver(session)
    if thread_id:
        existing_row = session.scalars(
            select(Grievance).where(Grievance.thread_id == thread_id)
        ).first()
        if existing_row is not None:
            # Idempotency guard: prevent duplicate work orders, SLAs, or alerts on retry
            completed_graph = build_grievance_graph(session, cfg, checkpointer=saver)
            prev_snap = completed_graph.get_state({"configurable": {"thread_id": thread_id}})
            if prev_snap and prev_snap.values and prev_snap.values.get("grievance_id"):
                return dict(prev_snap.values)  # type: ignore[return-value]
            return _grievance_row_to_state(session, existing_row)

    if not thread_id:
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
        thread_id = draft_resp.thread_id

    graph = build_grievance_graph(session, cfg, checkpointer=saver)
    config: dict[str, Any] = {
        "configurable": {
            "thread_id": thread_id,
            "db_session": session,
            "settings": cfg,
        },
        "run_name": "grievance_policy_submission",
    }
    snap = graph.get_state(config)
    if not snap or not snap.values:
        raise ValueError(f"No draft checkpoint found for thread_id={thread_id!r}.")

    grievance_id = str(snap.values["grievance_id"])
    trace_session = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=snap.values.get("trace_id"),
        settings=cfg,
    )
    callbacks = trace_session.langchain_callbacks()
    if callbacks:
        config["callbacks"] = callbacks

    resume_payload: dict[str, Any] = {
        "citizen_confirmed": bool(request.citizen_confirmed),
        "disputed": bool(request.disputed),
    }
    if request.description:
        resume_payload["description"] = request.description
    if request.category_id:
        resume_payload["category_id"] = request.category_id
    if request.subcategory:
        resume_payload["subcategory"] = request.subcategory
    if request.location is not None:
        resume_payload["location"] = request.location
    if request.taluka is not None:
        resume_payload["taluka"] = request.taluka
    if request.locality is not None:
        resume_payload["locality"] = request.locality
    if request.urgency:
        resume_payload["urgency"] = request.urgency
    if "confidence_override" in request.model_fields_set:
        resume_payload["confidence_override"] = request.confidence_override

    final_state: GrievanceState = graph.invoke(Command(resume=resume_payload), config=config)
    return final_state
