"""Unified LangGraph workflow nodes with shared finalizer and zero duplicate logic."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import (
    CategoryMaster,
    DepartmentDirectory,
    Grievance,
    GrievanceDuplicate,
    ReviewQueueItem,
    SlaPrediction,
)
from backend.app.graph.state import GrievanceState
from backend.app.observability.langfuse_client import SpanTimer, TraceSession
from backend.app.policy.confidence import evaluate_confidence
from backend.app.policy.rules import evaluate_policy_gate
from backend.app.services.audit import append_audit_event as _record_audit
from backend.app.services.cache import get_cache
from backend.app.services.duplicates import detect_cluster_surge, detect_duplicate_candidates
from backend.app.services.intake_llm import (
    detect_language,
    extract_location_components,
    run_structured_intake,
)
from backend.app.services.rag import index_live_grievance_embedding, retrieve_supporting_cases
from backend.app.services.sla import compute_category_sla, count_overdue_related_history
from backend.app.services.work_orders import (
    issue_simulated_work_order,
    record_simulated_notification,
)


def _holistic_priority(default_priority: str, *, sentiment: str, affected_scope: str) -> str:
    """Adjust priority holistically using severity, sentiment, and affected population scope."""
    rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
    inv = {0: "LOW", 1: "MEDIUM", 2: "HIGH", 3: "CRITICAL"}
    base = rank.get(default_priority, 1)
    is_public_urgent = affected_scope == "PUBLIC_HAZARD" or (
        sentiment == "URGENT" and affected_scope == "LOCALITY"
    )
    if is_public_urgent:
        base = max(base, 2)
    return inv[base]


def intake_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 1: Structured intake bounded to DB category_master + Langfuse generation span."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    grievance_id = state["grievance_id"]
    trace = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=state.get("trace_id"),
        settings=cfg,
    )

    lang = detect_language(state["original_text"], state.get("language", "en"))
    extracted, meta = run_structured_intake(
        session,
        complaint_text=state["original_text"],
        language=lang,
        location_hint=state.get("location"),
        taluka_hint=state.get("taluka"),
        locality_hint=state.get("locality"),
        settings=cfg,
    )

    cat: CategoryMaster | None = (
        session.get(CategoryMaster, extracted.category_id) if extracted.category_id else None
    )
    dept: DepartmentDirectory | None = (
        session.get(DepartmentDirectory, cat.responsible_department_id) if cat else None
    )

    raw_conf = (
        state["confidence_override"]
        if "confidence_override" in state and state["confidence_override"] is not None
        else extracted.confidence
    )
    conf, conf_level = evaluate_confidence(raw_conf)

    token_usage = {
        "prompt_tokens": meta.prompt_tokens,
        "completion_tokens": meta.completion_tokens,
        "total_tokens": meta.total_tokens,
    }
    trace.record_span(
        "intake_generation",
        latency_ms=timer.elapsed_ms(),
        is_generation=True,
        model_name=meta.model_name,
        token_usage=token_usage,
        attributes={
            "prompt_version": "intake-v1.0",
            "llm_mode": meta.llm_mode,
            "confidence": conf,
            "confidence_level": conf_level,
            "category_suggestion": cat.category_id if cat else None,
            "language": lang,
        },
    )

    return {
        **state,
        "language": lang,
        "description": extracted.description,
        "category_id": cat.category_id if cat else None,
        "subcategory": cat.subcategory if cat else None,
        "department_id": dept.department_id if dept else None,
        "taluka": extracted.taluka,
        "locality": extracted.locality,
        "location": extracted.location,
        "urgency": extracted.urgency,
        "priority": _holistic_priority(
            cat.default_priority if cat else extracted.urgency,
            sentiment=extracted.sentiment,
            affected_scope=extracted.affected_scope,
        ),
        "sentiment": extracted.sentiment,
        "affected_scope": extracted.affected_scope,
        "confidence": conf,
        "confidence_level": conf_level,
        "missing_information": extracted.missing_information,
        "sensitive": bool(cat.sensitive) if cat else False,
        "identity_hiding": bool(cat.identity_hiding) if cat else False,
        "auto_resolution_allowed": bool(cat.auto_resolution_allowed) if cat else False,
        "sla_days": cat.sla_days if cat else None,
        "concise_rationale": extracted.concise_rationale,
        "llm_mode": meta.llm_mode,
        "model_name": meta.model_name,
        "token_usage": token_usage,
        "trace_id": trace.trace_id,
        "status": "DRAFT",
    }


def structured_validation_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 2: Validate structured fields, confidence contract, and DB category existence."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    errors = list(state.get("errors", []))

    raw_conf = (
        state["confidence_override"]
        if "confidence_override" in state
        else state.get("confidence")
    )
    conf, conf_level = evaluate_confidence(raw_conf)

    cat: CategoryMaster | None = (
        session.get(CategoryMaster, state["category_id"]) if state.get("category_id") else None
    )
    if state.get("category_id") and cat is None:
        errors.append(f"Invalid category_id {state.get('category_id')} not in category_master.")

    if conf_level == "INVALID":
        errors.append("Confidence is missing, malformed, or out of [0, 1] range.")

    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    span_name = (
        "post_confirmation_validation"
        if state.get("status") not in {None, "", "DRAFT"}
        else "structured_output_validation"
    )
    trace.record_span(
        span_name,
        latency_ms=timer.elapsed_ms(),
        attributes={
            "valid_category": cat is not None,
            "confidence": conf,
            "confidence_level": conf_level,
            "missing_information": state.get("missing_information", []),
            "error_count": len(errors),
        },
    )

    resolved_priority = _holistic_priority(
        cat.default_priority if cat else state.get("priority", "MEDIUM"),
        sentiment=state.get("sentiment", "CONCERNED"),
        affected_scope=state.get("affected_scope", "LOCALITY"),
    )

    return {
        **state,
        "confidence": conf,
        "confidence_level": conf_level,
        "subcategory": cat.subcategory if cat else state.get("subcategory"),
        "sensitive": bool(cat.sensitive) if cat else False,
        "identity_hiding": bool(cat.identity_hiding) if cat else False,
        "auto_resolution_allowed": bool(cat.auto_resolution_allowed) if cat else False,
        "department_id": cat.responsible_department_id if cat else state.get("department_id"),
        "sla_days": cat.sla_days if cat else state.get("sla_days"),
        "priority": resolved_priority,
        "errors": errors,
        "status": "AWAITING_CONFIRMATION" if not state.get("citizen_confirmed") else "CONFIRMED",
    }


def _apply_citizen_resume_edits(
    session: Session, state: GrievanceState, resume_payload: dict[str, Any]
) -> GrievanceState:
    """Merge citizen confirmation updates/edits back into GrievanceState cleanly."""
    updated: GrievanceState = {**state}
    if resume_payload.get("description"):
        updated["description"] = str(resume_payload["description"])
    if resume_payload.get("category_id"):
        updated["category_id"] = str(resume_payload["category_id"])
    if resume_payload.get("subcategory"):
        updated["subcategory"] = str(resume_payload["subcategory"])
    if resume_payload.get("location") is not None:
        loc_str = str(resume_payload["location"])
        updated["location"] = loc_str
        if resume_payload.get("taluka") is None and resume_payload.get("locality") is None:
            parsed_tal, parsed_loc, parsed_fmt = extract_location_components(session, loc_str)
            if parsed_tal is not None:
                updated["taluka"] = parsed_tal
            if parsed_loc is not None:
                updated["locality"] = parsed_loc
            if parsed_fmt is not None:
                updated["location"] = parsed_fmt
    if resume_payload.get("taluka") is not None:
        updated["taluka"] = str(resume_payload["taluka"])
    if resume_payload.get("locality") is not None:
        updated["locality"] = str(resume_payload["locality"])
    if resume_payload.get("urgency"):
        updated["urgency"] = str(resume_payload["urgency"])
    if "citizen_confirmed" in resume_payload:
        updated["citizen_confirmed"] = bool(resume_payload["citizen_confirmed"])
    if "disputed" in resume_payload:
        updated["disputed"] = bool(resume_payload["disputed"])
    if "confidence_override" in resume_payload:
        updated["confidence_override"] = resume_payload["confidence_override"]
    return updated


def citizen_confirmation_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 3: Native LangGraph interrupt() for citizen confirmation, then post-edit sync."""
    cfg = settings or get_settings()
    resume_data = interrupt(
        {
            "thread_id": state["thread_id"],
            "grievance_id": state["grievance_id"],
            "category_id": state.get("category_id"),
            "confidence_level": state.get("confidence_level"),
            "confirmation_required": True,
        }
    )

    timer = SpanTimer()
    working_state = (
        _apply_citizen_resume_edits(session, state, resume_data)
        if isinstance(resume_data, dict)
        else dict(state)
    )
    # Re-validate after citizen confirmation/edits so category & confidence stay synchronized
    working_state = structured_validation_node(working_state, session, cfg)

    confirmed = bool(working_state.get("citizen_confirmed", False))
    audit_ids = list(working_state.get("audit_event_ids", []))
    if confirmed:
        aud_id = _record_audit(
            session,
            grievance_id=working_state["grievance_id"],
            actor_type="CITIZEN",
            actor_name=working_state.get("citizen_id", "demo-citizen"),
            action="CITIZEN_CONFIRMATION",
            output_summary=(
                f"Citizen confirmed draft under {working_state.get('category_id')} "
                f"(confidence={working_state.get('confidence_level')})."
            ),
            confidence=working_state.get("confidence"),
            policy_result="CONFIRMED_FOR_POLICY_CHECK",
        )
        audit_ids.append(aud_id)

    trace = TraceSession.load_or_create(
        grievance_id=working_state["grievance_id"],
        trace_id=working_state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "citizen_confirmation",
        latency_ms=timer.elapsed_ms(),
        attributes={"citizen_confirmed": confirmed},
    )

    return {
        **working_state,
        "citizen_confirmed": confirmed,
        "audit_event_ids": audit_ids,
    }


def policy_gate_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 4: Deterministic Python policy gate reading category_master from DB."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    raw_conf = (
        state["confidence_override"]
        if "confidence_override" in state
        else state.get("confidence")
    )

    result = evaluate_policy_gate(
        session,
        category_id=state.get("category_id"),
        raw_confidence=raw_conf,
        citizen_confirmed=bool(state.get("citizen_confirmed", False)),
        disputed=bool(state.get("disputed", False)),
        description=state.get("description"),
        location=state.get("location"),
        missing_information=state.get("missing_information", []),
    )

    audit_ids = list(state.get("audit_event_ids", []))
    aud_id = _record_audit(
        session,
        grievance_id=state["grievance_id"],
        actor_type="POLICY_ENGINE",
        actor_name="deterministic-policy-gate",
        model_name=state.get("model_name"),
        action="POLICY_GATE_EVALUATION",
        output_summary=result.policy_reason,
        confidence=result.confidence,
        policy_result=result.policy_decision,
    )
    audit_ids.append(aud_id)

    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "policy_gate",
        latency_ms=timer.elapsed_ms(),
        attributes={
            "policy_decision": result.policy_decision,
            "policy_reason": result.policy_reason,
            "sensitive": result.sensitive,
            "identity_hiding": result.identity_hiding,
            "auto_resolution_allowed": result.auto_resolution_allowed,
            "human_review_required": result.human_review_required,
            "blocking_flags": result.blocking_flags,
            "confidence": result.confidence,
            "confidence_level": result.confidence_level,
        },
    )

    return {
        **state,
        "confidence": result.confidence,
        "confidence_level": result.confidence_level,
        "sensitive": result.sensitive,
        "identity_hiding": result.identity_hiding,
        "auto_resolution_allowed": result.auto_resolution_allowed,
        "policy_decision": result.policy_decision,
        "policy_reason": result.policy_reason,
        "human_review_required": result.human_review_required,
        "officer_review_recommended": result.policy_decision == "OFFICER_REVIEW_RECOMMENDED",
        "blocking_flags": result.blocking_flags,
        "audit_event_ids": audit_ids,
    }


def retrieval_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 5: Hybrid Case Memory / RAG retrieval (supporting evidence only)."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    is_protected = bool(state.get("sensitive") or state.get("identity_hiding"))
    query_text = (
        f"{state.get('subcategory') or ''} {state.get('taluka') or ''}".strip()
        if is_protected
        else (state.get("description") or state["original_text"])
    )
    cases = retrieve_supporting_cases(
        session,
        query_text=query_text or state["original_text"],
        category_id=state.get("category_id"),
        taluka=None if is_protected else state.get("taluka"),
        locality=None if is_protected else state.get("locality"),
        top_k=5,
        exclude_grievance_id=state["grievance_id"],
        settings=cfg,
    )
    retrieved_ids = [str(c["grievance_id"]) for c in cases]

    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "retrieval",
        latency_ms=timer.elapsed_ms(),
        attributes={
            "retrieved_ids": retrieved_ids,
            "result_count": len(cases),
            "top_similarity": cases[0]["similarity"] if cases else 0.0,
            "note": "Supporting evidence only. Not a final decision.",
        },
    )
    return {**state, "retrieved_cases": cases}


def duplicate_detection_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 6: Non-destructive duplicate scoring + chronic cluster-surge escalation."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    is_protected = bool(state.get("sensitive") or state.get("identity_hiding"))
    sub_dt = datetime.fromisoformat(
        state.get("submission_date") or datetime.now(UTC).isoformat()
    )

    if is_protected:
        matches: list[dict[str, object]] = []
        max_score = 0.0
        surge = False
        surge_count = 0
    else:
        matches, max_score = detect_duplicate_candidates(
            session,
            new_grievance_id=state["grievance_id"],
            complaint_text=state.get("description") or state["original_text"],
            category_id=state.get("category_id"),
            taluka=state.get("taluka"),
            locality=state.get("locality"),
            submission_date=sub_dt,
            top_k=5,
            settings=cfg,
        )
        surge, surge_count = detect_cluster_surge(
            session,
            matches=matches,
            category_id=state.get("category_id"),
            locality=state.get("locality"),
            submission_date=sub_dt,
        )

    policy_decision = state.get("policy_decision", "ROUTINE_ELIGIBLE")
    policy_reason = state.get("policy_reason", "")
    human_review_required = bool(state.get("human_review_required", False))
    officer_recommended = bool(state.get("officer_review_recommended", False))
    priority = state.get("priority", "MEDIUM")
    audit_ids = list(state.get("audit_event_ids", []))

    if max_score >= 0.85 and policy_decision in {"ROUTINE_ELIGIBLE", "OFFICER_REVIEW_RECOMMENDED"}:
        policy_decision = "DUPLICATE_ALERT_HUMAN_REVIEW"
        policy_reason = (
            f"{policy_reason} Probable duplicate detected (score={max_score:.2f} >= 0.85); "
            "routed to officer review while preserving both grievance IDs."
        ).strip()
        human_review_required = True
        officer_recommended = True
    elif max_score >= 0.65:
        officer_recommended = True
        policy_reason = (
            f"{policy_reason} Possible related case warning (score={max_score:.2f} in 0.65..0.84); "
            "officer review recommended while preserving both grievance IDs."
        ).strip()

    if surge:
        rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
        if rank.get(priority, 1) < 2:
            priority = "HIGH"
        aud_id = _record_audit(
            session,
            grievance_id=state["grievance_id"],
            actor_type="AI_SYSTEM_DEMO",
            actor_name="cluster-surge-detector",
            action="CLUSTER_SURGE_ALERT",
            output_summary=(
                f"Detected {surge_count} recent grievances in same locality/category (30d window); "
                f"escalated priority to {priority}."
            ),
            confidence=state.get("confidence"),
            policy_result=policy_decision,
            tool_name="detect_cluster_surge",
            tool_result=f"SURGE:{surge_count}",
        )
        audit_ids.append(aud_id)

    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "duplicate_detection",
        latency_ms=timer.elapsed_ms(),
        attributes={
            "duplicate_score": max_score,
            "possible_duplicate_ids": [str(m["related_grievance_id"]) for m in matches],
            "alert_levels": [str(m["alert_level"]) for m in matches],
            "cluster_surge": surge,
            "silent_merge_prevented": True,
        },
    )
    return {
        **state,
        "possible_duplicates": matches,
        "duplicate_score": max_score,
        "policy_decision": policy_decision,
        "policy_reason": policy_reason,
        "human_review_required": human_review_required,
        "officer_review_recommended": officer_recommended,
        "priority": priority,
        "audit_event_ids": audit_ids,
    }


def sla_prediction_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 7: Compute SLA due date and risk from category_master.sla_days."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    sub_dt = datetime.fromisoformat(
        state.get("submission_date") or datetime.now(UTC).isoformat()
    )
    sla_info = compute_category_sla(
        session,
        category_id=state.get("category_id"),
        submission_date=sub_dt,
        fallback_sla_days=int(state.get("sla_days") or 5),
    )
    sla_days = sla_info["sla_days"]
    due_dt = sla_info["due_date"]
    remaining_days = sla_info["remaining_days"]
    sla_risk = sla_info["sla_risk"]
    overdue_history = count_overdue_related_history(
        session, category_id=state.get("category_id"), locality=state.get("locality")
    )

    audit_ids = list(state.get("audit_event_ids", []))
    if sla_risk in {"AT_RISK", "OVERDUE"} or overdue_history > 0:
        aud_id = _record_audit(
            session,
            grievance_id=state["grievance_id"],
            actor_type="AI_SYSTEM_DEMO",
            actor_name="sla-prediction-engine",
            action="CREATE_SLA_ALERT",
            output_summary=(
                f"Demo SLA prediction={sla_risk} (sla_days={sla_days}, "
                f"remaining_days={remaining_days}, related_overdue_history={overdue_history}). "
                "Recommendation only."
            ),
            confidence=state.get("confidence"),
            policy_result=state.get("policy_decision"),
            tool_name="create_sla_alert",
            tool_result=f"ALERT:{sla_risk}",
        )
        audit_ids.append(aud_id)

    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "sla_prediction",
        latency_ms=timer.elapsed_ms(),
        attributes={
            "sla_days": sla_days,
            "due_date": due_dt.isoformat(),
            "remaining_days": remaining_days,
            "sla_risk": sla_risk,
            "related_overdue_history": overdue_history,
            "is_recommendation": True,
        },
    )
    return {
        **state,
        "sla_days": sla_days,
        "due_date": due_dt.isoformat(),
        "sla_risk": sla_risk,
        "audit_event_ids": audit_ids,
    }


def human_review_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 8A: Route sensitive, uncertain, unconfirmed, disputed, or duplicate cases."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    grievance_id = state["grievance_id"]
    audit_ids = list(state.get("audit_event_ids", []))

    final_status = (
        "AWAITING_CONFIRMATION"
        if state.get("policy_decision") == "AWAITING_CITIZEN_CONFIRMATION"
        else "HUMAN_REVIEW_REQUIRED"
    )

    aud_id = _record_audit(
        session,
        grievance_id=grievance_id,
        actor_type="AI_SYSTEM_DEMO",
        actor_name="langgraph-human-review-router",
        model_name=state.get("model_name"),
        action="ROUTE_TO_HUMAN_REVIEW",
        output_summary=(
            f"Queued for mandatory human review ({final_status}). "
            "No automatic work order or auto-closure permitted."
        ),
        confidence=state.get("confidence"),
        policy_result=state.get("policy_decision"),
        tool_name="create_mock_work_order",
        tool_result="BLOCKED_BY_POLICY_HUMAN_REVIEW_REQUIRED",
    )
    audit_ids.append(aud_id)

    if final_status == "HUMAN_REVIEW_REQUIRED":
        dept_hr = (
            session.get(DepartmentDirectory, state["department_id"])
            if state.get("department_id")
            else None
        )
        record_simulated_notification(
            session,
            grievance_id=grievance_id,
            department=dept_hr,
            message_summary=(
                f"Simulated officer review alert for {grievance_id} ({final_status}). "
                "Sensitive content withheld; external channels NOT contacted."
            ),
        )

    trace = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "routing",
        latency_ms=timer.elapsed_ms(),
        attributes={
            "route": "human_review_node",
            "department_id": state.get("department_id"),
            "human_review_required": True,
        },
    )
    trace.record_span(
        "tool_authorization",
        latency_ms=0.2,
        attributes={
            "tool_name": "create_mock_work_order",
            "authorized": False,
            "reason": state.get("policy_decision"),
        },
    )
    trace.record_span(
        "mock_work_order",
        latency_ms=0.1,
        attributes={
            "work_order_created": False,
            "blocked": True,
            "reason": (
                "Sensitive, uncertain, duplicate, or human-review case "
                "cannot auto-create work order."
            ),
        },
    )
    return {
        **state,
        "human_review_required": True,
        "officer_review_recommended": bool(
            state.get("officer_review_recommended")
            or final_status == "HUMAN_REVIEW_REQUIRED"
        ),
        "work_order_created": False,
        "status": final_status,
        "audit_event_ids": audit_ids,
    }


def routing_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 8B-1: Resolve responsible department from DB category_master -> department_directory."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    cat = session.get(CategoryMaster, state["category_id"]) if state.get("category_id") else None
    dept = (
        session.get(DepartmentDirectory, cat.responsible_department_id)
        if cat
        else None
    )
    dept_id = dept.department_id if dept else state.get("department_id")
    dept_name = dept.department_name if dept else state.get("department_assigned")

    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "routing",
        latency_ms=timer.elapsed_ms(),
        attributes={
            "route": "routine_controlled_action",
            "department_id": dept_id,
            "department_name": dept_name,
            "officer_review_recommended": bool(state.get("officer_review_recommended", False)),
        },
    )
    return {
        **state,
        "department_id": dept_id,
        "department_assigned": dept_name,
    }


def action_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 8B-2: Authorize & create simulated work order for cleared routine cases."""
    timer = SpanTimer()
    cfg = settings or get_settings()
    grievance_id = state["grievance_id"]
    audit_ids = list(state.get("audit_event_ids", []))

    can_create_wo = (
        bool(state.get("citizen_confirmed", False))
        and not bool(state.get("sensitive", False))
        and not bool(state.get("identity_hiding", False))
        and not bool(state.get("disputed", False))
        and state.get("confidence_level") in {"HIGH", "MEDIUM"}
        and state.get("policy_decision") in {"ROUTINE_ELIGIBLE", "OFFICER_REVIEW_RECOMMENDED"}
        and bool(state.get("department_id"))
    )

    final_status = "SIMULATED_WORK_ORDER_CREATED" if can_create_wo else "HUMAN_REVIEW_REQUIRED"
    if state.get("officer_review_recommended") and can_create_wo:
        final_status = "ROUTED_OFFICER_REVIEW_RECOMMENDED"

    work_order_id: str | None = None
    if can_create_wo:
        cat_id = state.get("category_id")
        cat = session.get(CategoryMaster, cat_id) if cat_id else None
        work_order_id, aud_id = issue_simulated_work_order(
            session,
            grievance_id=grievance_id,
            department_id=str(state["department_id"]),
            subcategory=state.get("subcategory"),
            location=state.get("location"),
            category=cat,
            actor_type="AI_SYSTEM_DEMO",
            actor_name="controlled-action-node",
            created_by="AI_SYSTEM_DEMO",
            model_name=state.get("model_name"),
            confidence=state.get("confidence"),
            policy_result=state.get("policy_decision"),
            sensitive=bool(state.get("sensitive", False)),
            identity_hiding=bool(state.get("identity_hiding", False)),
        )
        if aud_id:
            audit_ids.append(aud_id)

    trace = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "tool_authorization",
        latency_ms=0.3,
        attributes={
            "tool_name": "create_mock_work_order",
            "authorized": can_create_wo,
            "policy_decision": state.get("policy_decision"),
        },
    )
    trace.record_span(
        "mock_work_order",
        latency_ms=timer.elapsed_ms(),
        attributes={
            "work_order_created": can_create_wo,
            "work_order_id": work_order_id,
            "is_simulated": True,
            "external_contact_called": False,
        },
    )
    return {
        **state,
        "work_order_created": can_create_wo,
        "work_order_id": work_order_id,
        "status": final_status,
        "audit_event_ids": audit_ids,
    }


def _persist_grievance_record(
    session: Session, state: GrievanceState, *, status: str
) -> Grievance:
    sub_dt = datetime.fromisoformat(
        state.get("submission_date") or datetime.now(UTC).isoformat()
    )
    due_raw = state.get("due_date")
    due_dt = datetime.fromisoformat(due_raw) if due_raw else None
    row = session.get(Grievance, state["grievance_id"])
    if row is None:
        row = Grievance(grievance_id=state["grievance_id"])
        session.add(row)

    row.citizen_id = state.get("citizen_id", "demo-citizen")
    row.original_text = state["original_text"]
    row.language = state.get("language", "en")
    row.description = state.get("description", state["original_text"])
    row.category_id = state.get("category_id")
    row.subcategory = state.get("subcategory")
    row.department_id = state.get("department_id")
    row.taluka = state.get("taluka")
    row.locality = state.get("locality")
    row.location = state.get("location")
    row.urgency = state.get("urgency", "MEDIUM")
    row.priority = state.get("priority", "MEDIUM")
    row.sentiment = state.get("sentiment", "CONCERNED")
    row.affected_scope = state.get("affected_scope", "LOCALITY")
    row.confidence = state.get("confidence")
    row.confidence_level = state.get("confidence_level", "INVALID")
    row.missing_information = list(state.get("missing_information", []))
    row.sensitive = bool(state.get("sensitive", False))
    row.identity_hiding = bool(state.get("identity_hiding", False))
    row.auto_resolution_allowed = bool(state.get("auto_resolution_allowed", False))
    row.policy_decision = state.get("policy_decision", "PENDING")
    row.policy_reason = state.get("policy_reason", "")
    row.human_review_required = bool(state.get("human_review_required", True))
    row.citizen_confirmed = bool(state.get("citizen_confirmed", False))
    row.disputed = bool(state.get("disputed", False))
    row.department_assigned = state.get("department_assigned")
    row.work_order_created = bool(state.get("work_order_created", False))
    row.sla_days = state.get("sla_days")
    row.submission_date = sub_dt
    row.due_date = due_dt
    row.sla_risk = state.get("sla_risk")
    row.status = status
    row.audit_event_ids = list(state.get("audit_event_ids", []))
    row.retrieved_evidence_snapshot = [
        {
            "grievance_id": c.get("grievance_id"),
            "source_type": c.get("source_type"),
            "similarity": c.get("similarity"),
            "category_id": c.get("category_id"),
        }
        for c in state.get("retrieved_cases", [])
    ]
    row.trace_id = state.get("trace_id")
    row.thread_id = state.get("thread_id")
    row.data_origin = "SYNTHETIC_DEMO"
    session.flush()
    return row


def _persist_duplicates_and_alerts(
    session: Session,
    state: GrievanceState,
    audit_ids: list[str],
) -> None:
    """Persist duplicate relationships (no merge) and create audit alerts if warranted."""
    grievance_id = state["grievance_id"]
    for dup in state.get("possible_duplicates", []):
        alert_level = str(dup.get("alert_level", "NONE"))
        if alert_level == "NONE":
            continue
        dup_id = f"DUP-{uuid4().hex[:12].upper()}"
        session.add(
            GrievanceDuplicate(
                id=dup_id,
                new_grievance_id=grievance_id,
                related_grievance_id=str(dup["related_grievance_id"]),
                related_source_type=str(dup.get("related_source_type", "history")),
                duplicate_score=float(dup.get("duplicate_score", 0.0)),
                text_similarity=float(dup.get("text_similarity", 0.0)),
                location_similarity=float(dup.get("location_similarity", 0.0)),
                time_proximity=float(dup.get("time_proximity", 0.0)),
                alert_level=alert_level,
                review_status=str(dup.get("review_status", "PENDING_REVIEW")),
                note=str(dup.get("note", "Preserved both grievance IDs; no silent merge.")),
            )
        )
        aud_id = _record_audit(
            session,
            grievance_id=grievance_id,
            actor_type="AI_SYSTEM_DEMO",
            actor_name="duplicate-detector",
            action="CREATE_DUPLICATE_ALERT",
            output_summary=(
                f"{alert_level} against {dup['related_grievance_id']} "
                f"(score={dup['duplicate_score']}). Both grievance IDs preserved; no silent merge."
            ),
            confidence=state.get("confidence"),
            policy_result=state.get("policy_decision"),
            tool_name="create_duplicate_alert",
            tool_result=f"CREATED:{dup_id}",
        )
        audit_ids.append(aud_id)


def persist_and_finalize_node(
    state: GrievanceState,
    session: Session,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 9: Single converging finalizer persisting record, review queue, SLA, RAG & trace."""
    cfg = settings or get_settings()
    grievance_id = state["grievance_id"]
    final_status = state.get("status", "HUMAN_REVIEW_REQUIRED")
    audit_ids = list(state.get("audit_event_ids", []))
    sub_dt = datetime.fromisoformat(
        state.get("submission_date") or datetime.now(UTC).isoformat()
    )

    row = _persist_grievance_record(session, state, status=final_status)
    _persist_duplicates_and_alerts(session, state, audit_ids)

    if state.get("sla_days") and state.get("due_date"):
        due_dt = datetime.fromisoformat(str(state["due_date"]))
        remaining = (due_dt - datetime.now(UTC)).total_seconds() / 86400.0
        session.add(
            SlaPrediction(
                id=f"SLA-{uuid4().hex[:12].upper()}",
                grievance_id=grievance_id,
                category_id=state.get("category_id"),
                sla_days=int(state["sla_days"] or 5),
                submission_date=sub_dt,
                due_date=due_dt,
                remaining_days=round(remaining, 2),
                sla_risk=state.get("sla_risk") or "ON_TRACK",
                is_recommendation=True,
            )
        )

    needs_review_row = (
        final_status == "HUMAN_REVIEW_REQUIRED" or bool(state.get("officer_review_recommended"))
    )
    if needs_review_row:
        existing_rev = session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.grievance_id == grievance_id)
        ).one_or_none()
        if existing_rev is None:
            session.add(
                ReviewQueueItem(
                    id=f"REV-{uuid4().hex[:12].upper()}",
                    grievance_id=grievance_id,
                    reason=state.get("policy_reason", "Human review required by policy gate."),
                    priority=state.get("priority", "HIGH"),
                    sensitive=bool(state.get("sensitive", False)),
                    identity_hiding=bool(state.get("identity_hiding", False)),
                    confidence=state.get("confidence"),
                    confidence_level=state.get("confidence_level", "INVALID"),
                    review_status="PENDING",
                )
            )

    cat = session.get(CategoryMaster, state["category_id"]) if state.get("category_id") else None
    index_live_grievance_embedding(
        session,
        grievance_id=grievance_id,
        text=state.get("description", state["original_text"]),
        category_id=state.get("category_id"),
        category=cat.category if cat else None,
        subcategory=state.get("subcategory"),
        taluka=state.get("taluka"),
        locality=state.get("locality"),
        submission_date=sub_dt.date(),
        status=final_status,
        sensitive=bool(state.get("sensitive", False)),
        identity_hiding=bool(state.get("identity_hiding", False)),
        settings=cfg,
    )

    row.audit_event_ids = audit_ids
    session.commit()
    get_cache().invalidate_prefix("hotspots:", settings=cfg)

    trace = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    trace.record_span(
        "final_status",
        latency_ms=0.2,
        attributes={
            "status": final_status,
            "policy_decision": state.get("policy_decision"),
            "confidence": state.get("confidence"),
            "confidence_level": state.get("confidence_level"),
            "human_override": False,
        },
    )
    trace.finish()
    return {**state, "audit_event_ids": audit_ids}


def route_after_enrichment(state: GrievanceState) -> str:
    """Conditional edge routing cleared routine cases vs mandatory human review."""
    if (
        state.get("policy_decision") in {"ROUTINE_ELIGIBLE", "OFFICER_REVIEW_RECOMMENDED"}
        and float(state.get("duplicate_score", 0.0)) < 0.85
    ):
        return "routing_node"
    return "human_review_node"


def serialize_state_for_checkpoint(state: GrievanceState) -> dict[str, Any]:
    """Ensure checkpoint JSON is strictly serializable."""
    return {
        k: v
        for k, v in state.items()
        if k != "confidence_override" or v is None or isinstance(v, (str, int, float, bool))
    }
