"""Unified LangGraph StateGraph with cached compilation & native interrupt()/Command HITL."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from sqlalchemy import Engine, select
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
    route_after_policy,
    route_after_retrieval,
    routing_node,
    sla_prediction_node,
    structured_validation_node,
    voice_transcribe_node,
)
from backend.app.graph.state import GrievanceState
from backend.app.observability.langfuse_client import TraceSession
from backend.app.policy.confidence import confidence_explanation
from backend.app.schemas.grievance import GrievanceSubmitRequest
from backend.app.schemas.intake import (
    IntakeDraftRequest,
    IntakeDraftResponse,
    VoiceIntakeRequest,
    VoiceIntakeResponse,
)
from backend.app.security.auth import ActorContext

_COMPILED_GRAPH_CACHE: dict[str, Any] = {}
_GRAPH_CACHE_LOCK = threading.Lock()


def _compile_grievance_graph(
    *,
    session: Session | None = None,
    settings: Settings | None = None,
    checkpointer: SqlAlchemyCheckpointSaver,
) -> Any:
    builder = StateGraph(GrievanceState)
    node_specs = [
        ("voice_transcribe_node", voice_transcribe_node),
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

    builder.add_edge(START, "voice_transcribe_node")
    builder.add_edge("voice_transcribe_node", "intake_node")
    builder.add_edge("intake_node", "structured_validation_node")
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
    builder.add_conditional_edges(
        "retrieval_node",
        route_after_retrieval,
        {
            "sla_prediction_node": "sla_prediction_node",
            "duplicate_detection_node": "duplicate_detection_node",
        },
    )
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
    return builder.compile(checkpointer=checkpointer)


def _get_cached_graph(bind: Engine) -> Any:
    """Return process-cached compiled StateGraph keyed by DB URL (no bound session)."""
    cache_key = str(bind.url)
    with _GRAPH_CACHE_LOCK:
        cached = _COMPILED_GRAPH_CACHE.get(cache_key)
        if cached is not None:
            return cached
        saver = SqlAlchemyCheckpointSaver(bind)
        compiled = _compile_grievance_graph(checkpointer=saver)
        _COMPILED_GRAPH_CACHE[cache_key] = compiled
        return compiled


def build_grievance_graph(
    session: Session | None = None,
    settings: Settings | None = None,
    *,
    checkpointer: SqlAlchemyCheckpointSaver | None = None,
) -> Any:
    """Compile or return cached LangGraph workflow with native interrupt() pause/resume."""
    if session is None and settings is None and checkpointer is None:
        return _get_cached_graph(get_engine(get_settings()))
    saver = checkpointer or SqlAlchemyCheckpointSaver(
        session if session is not None else get_engine(settings)
    )
    return _compile_grievance_graph(
        session=session,
        settings=settings,
        checkpointer=saver,
    )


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
        "pending_audit_events": [],
        "pending_notifications": [],
    }


def _build_draft_response(
    session: Session,
    *,
    thread_id: str,
    grievance_id: str,
    out_state: GrievanceState,
    fallback_description: str,
) -> IntakeDraftResponse:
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

    missing_items = list(out_state.get("missing_information", []))
    clarification_questions = [
        f"Please provide {item.strip().rstrip('.')}."
        for item in missing_items
        if str(item).strip()
    ]
    alternative_departments: list[dict[str, Any]] = []
    if cat is not None:
        from backend.app.db.models import DepartmentCapability

        caps = session.scalars(
            select(DepartmentCapability).where(
                DepartmentCapability.category_id == cat.category_id,
                DepartmentCapability.is_active.is_(True),
            )
        ).all()
        for cap in caps:
            if dept is not None and cap.department_id == dept.department_id:
                continue
            alt_d = session.get(DepartmentDirectory, cap.department_id)
            if alt_d is not None and alt_d.is_active:
                alternative_departments.append(
                    {
                        "department_id": alt_d.department_id,
                        "department_name": alt_d.department_name,
                        "role_type": cap.role_type,
                    }
                )

    conf_level = out_state.get("confidence_level", "INVALID")
    return IntakeDraftResponse(
        thread_id=thread_id,
        grievance_id=grievance_id,
        original_text=out_state["original_text"],
        language=out_state.get("language", "en"),
        description=out_state.get("description", fallback_description),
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
        missing_information=missing_items,
        clarification_questions=clarification_questions,
        alternative_departments=alternative_departments,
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
        prompt_injection_detected=bool(out_state.get("prompt_injection_detected", False)),
        prompt_injection_triggers=list(out_state.get("prompt_injection_triggers") or []),
    )


def _is_protected_trace_state(state: dict[str, Any]) -> bool:
    return bool(
        state.get("sensitive")
        or state.get("identity_hiding")
        or state.get("ml_sensitive_flagged")
    )


def _build_stage1_trace_input(
    initial_state: GrievanceState, final_stage1_state: dict[str, Any]
) -> dict[str, Any]:
    protected = _is_protected_trace_state(final_stage1_state)
    is_voice = bool(
        initial_state.get("audio_base64") or initial_state.get("transcript_override")
    )
    return {
        "grievance_id": initial_state.get("grievance_id"),
        "thread_id": initial_state.get("thread_id"),
        "input_channel": "voice" if is_voice else "text",
        "language": final_stage1_state.get("language") or initial_state.get("language"),
        "complaint_summary": (
            "[REDACTED SENSITIVE COMPLAINT]"
            if protected
            else str(initial_state.get("original_text") or "")[:500]
        ),
        "location_hint": (
            "[PROTECTED]"
            if protected
            else (
                initial_state.get("location")
                or initial_state.get("locality")
                or initial_state.get("taluka")
            )
        ),
    }


def _build_stage_trace_output(state: dict[str, Any]) -> dict[str, Any]:
    protected = _is_protected_trace_state(state)
    return {
        "grievance_id": state.get("grievance_id"),
        "status": state.get("status"),
        "category_id": state.get("category_id"),
        "subcategory": state.get("subcategory"),
        "department_id": state.get("department_id"),
        "department_assigned": state.get("department_assigned"),
        "location": "[PROTECTED]" if protected else state.get("location"),
        "priority": state.get("priority"),
        "urgency": state.get("urgency"),
        "confidence": state.get("confidence"),
        "confidence_level": state.get("confidence_level"),
        "sensitive": bool(state.get("sensitive")),
        "policy_decision": state.get("policy_decision"),
        "human_review_required": state.get("human_review_required"),
        "work_order_created": state.get("work_order_created"),
        "work_order_id": state.get("work_order_id"),
        "sla_risk": state.get("sla_risk"),
    }


def _build_stage2_trace_input(
    state: dict[str, Any], resume_payload: dict[str, Any]
) -> dict[str, Any]:
    protected = _is_protected_trace_state(state)
    return {
        "grievance_id": state.get("grievance_id"),
        "thread_id": state.get("thread_id"),
        "citizen_confirmed": bool(resume_payload.get("citizen_confirmed", False)),
        "disputed": bool(resume_payload.get("disputed", False)),
        "edited_fields": [
            k
            for k in (
                "description",
                "category_id",
                "subcategory",
                "location",
                "taluka",
                "locality",
                "urgency",
            )
            if resume_payload.get(k)
        ],
        "location": "[PROTECTED]" if protected else state.get("location"),
    }


def _invoke_draft_graph(
    session: Session,
    *,
    initial_state: GrievanceState,
    thread_id: str,
    grievance_id: str,
    cfg: Settings,
    run_name: str,
) -> GrievanceState:
    trace_session = TraceSession.load_or_create(
        grievance_id=grievance_id,
        settings=cfg,
    )
    initial_state["trace_id"] = trace_session.trace_id

    bind = session.get_bind()
    assert isinstance(bind, Engine)
    graph = _get_cached_graph(bind)
    config: dict[str, Any] = {
        "configurable": {
            "thread_id": thread_id,
            "db_session": session,
            "settings": cfg,
        },
        "run_name": run_name,
    }

    with trace_session.stage_span(
        "stage_1_intake_pipeline",
        as_type="agent",
        session_id=thread_id,
        trace_name=f"Grievance {grievance_id}",
        metadata={"run_name": run_name},
    ) as stage:
        graph.invoke(initial_state, config=config)
        session.commit()

        snap = graph.get_state(config)
        out_state = dict(snap.values)
        stage.set_input(_build_stage1_trace_input(initial_state, out_state))
        stage.set_output(_build_stage_trace_output(out_state))

    trace_session.flush(remote=True)
    return out_state  # type: ignore[return-value]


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

    sub_iso = request.submitted_at_override or datetime.now(UTC).isoformat()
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
        "submission_date": sub_iso,
        "audit_event_ids": [],
        "errors": [],
        "retrieved_cases": [],
        "possible_duplicates": [],
        "duplicate_score": 0.0,
        "pending_audit_events": [],
        "pending_notifications": [],
    }

    out_state = _invoke_draft_graph(
        session,
        initial_state=initial_state,
        thread_id=thread_id,
        grievance_id=grievance_id,
        cfg=cfg,
        run_name="grievance_intake_draft",
    )
    resp = _build_draft_response(
        session,
        thread_id=thread_id,
        grievance_id=grievance_id,
        out_state=out_state,
        fallback_description=request.complaint_text,
    )
    return resp


def run_voice_intake_draft_workflow(
    session: Session,
    request: VoiceIntakeRequest,
    *,
    settings: Settings | None = None,
) -> VoiceIntakeResponse:
    """Transcribe voice audio inside LangGraph, run intake + validation, and pause."""
    cfg = settings or get_settings()
    thread_id = f"thr-{uuid4().hex[:12]}"
    grievance_id = f"GRV-LIVE-{uuid4().hex[:8].upper()}"

    sub_iso = request.submitted_at_override or datetime.now(UTC).isoformat()
    initial_state: GrievanceState = {
        "thread_id": thread_id,
        "grievance_id": grievance_id,
        "citizen_id": request.citizen_id,
        "original_text": "",
        "language": request.language,
        "location": request.location_hint,
        "taluka": request.taluka_hint,
        "locality": request.locality_hint,
        "audio_base64": request.audio_base64,
        "audio_filename": request.audio_filename,
        "mime_type": request.mime_type,
        "transcript_override": request.transcript_override,
        "citizen_confirmed": False,
        "disputed": False,
        "submission_date": sub_iso,
        "audit_event_ids": [],
        "errors": [],
        "retrieved_cases": [],
        "possible_duplicates": [],
        "duplicate_score": 0.0,
        "pending_audit_events": [],
        "pending_notifications": [],
    }

    out_state = _invoke_draft_graph(
        session,
        initial_state=initial_state,
        thread_id=thread_id,
        grievance_id=grievance_id,
        cfg=cfg,
        run_name="grievance_voice_intake_draft",
    )
    draft = _build_draft_response(
        session,
        thread_id=thread_id,
        grievance_id=grievance_id,
        out_state=out_state,
        fallback_description=out_state.get("original_text", ""),
    )
    resp = VoiceIntakeResponse(
        **draft.model_dump(),
        transcribed_text=out_state["original_text"],
        transcription_mode=str(out_state.get("transcription_mode") or "transcript_supplied"),
        audio_filename=request.audio_filename,
    )
    return resp


def resume_or_submit_grievance(
    session: Session,
    request: GrievanceSubmitRequest,
    *,
    settings: Settings | None = None,
    actor: ActorContext | None = None,
) -> GrievanceState:
    """Resume interrupted draft via Command(resume=...) or run intake first, then finish."""
    cfg = settings or get_settings()
    thread_id = request.thread_id

    bind = session.get_bind()
    assert isinstance(bind, Engine)
    graph = _get_cached_graph(bind)

    if thread_id:
        existing_row = session.scalars(
            select(Grievance).where(Grievance.thread_id == thread_id)
        ).first()
        if existing_row is not None:
            # Idempotency guard: prevent duplicate work orders, SLAs, or alerts on retry
            prev_snap = graph.get_state({"configurable": {"thread_id": thread_id}})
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
            submitted_at_override=request.submitted_at_override,
        )
        draft_resp = run_intake_draft_workflow(session, draft_req, settings=cfg)
        thread_id = draft_resp.thread_id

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

    pre_state = dict(snap.values)
    if actor is not None and actor.role.strip().lower() == "citizen":
        owner_id = str(pre_state.get("citizen_id") or "")
        if owner_id:
            if actor.auth_mode == "jwt" or actor.user_id != "demo-user":
                if owner_id != actor.user_id:
                    raise PermissionError(
                        "You do not have permission to submit this draft thread."
                    )
            elif request.citizen_id != actor.user_id and owner_id != request.citizen_id:
                raise PermissionError(
                    "You do not have permission to submit this draft thread."
                )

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
    if request.submitted_at_override:
        resume_payload["submitted_at_override"] = request.submitted_at_override
    if "confidence_override" in request.model_fields_set:
        resume_payload["confidence_override"] = request.confidence_override

    trace_session = TraceSession.load_or_create(
        grievance_id=str(pre_state.get("grievance_id") or thread_id),
        trace_id=pre_state.get("trace_id"),
        settings=cfg,
    )
    with trace_session.stage_span(
        "stage_2_policy_execution_pipeline",
        as_type="agent",
        session_id=thread_id,
        trace_name=f"Grievance {trace_session.grievance_id}",
        input_data=_build_stage2_trace_input(pre_state, resume_payload),
        metadata={"run_name": "grievance_policy_submission"},
    ) as stage:
        final_state: GrievanceState = graph.invoke(
            Command(resume=resume_payload), config=config
        )
        stage.set_input(_build_stage2_trace_input(dict(final_state), resume_payload))
        stage.set_output(_build_stage_trace_output(dict(final_state)))

    trace_session.flush(remote=True)
    return final_state
