"""Policy gate and mandatory human-review routing nodes."""

from __future__ import annotations

from langchain_core.runnables import RunnableConfig
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.graph.nodes.intake import resolve_node_runtime
from backend.app.graph.state import GrievanceState
from backend.app.observability.langfuse_client import TraceSession
from backend.app.policy.rules import evaluate_policy_gate


def policy_gate_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 4: Deterministic Python policy gate reading category_master from DB."""
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    raw_conf = (
        state["confidence_override"]
        if "confidence_override" in state
        else state.get("confidence")
    )
    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step(
        "policy_gate",
        as_type="guardrail",
        input_data={
            "category_id": state.get("category_id"),
            "raw_confidence": raw_conf,
            "citizen_confirmed": bool(state.get("citizen_confirmed", False)),
            "disputed": bool(state.get("disputed", False)),
            "missing_information": state.get("missing_information", []),
        },
    ) as step:
        result = evaluate_policy_gate(
            db_session,
            category_id=state.get("category_id"),
            raw_confidence=raw_conf,
            citizen_confirmed=bool(state.get("citizen_confirmed", False)),
            disputed=bool(state.get("disputed", False)),
            description=state.get("description"),
            location=state.get("location"),
            missing_information=state.get("missing_information", []),
            complaint_text=state.get("original_text"),
            edited_description=state.get("description"),
            taluka=state.get("taluka"),
            settings=cfg,
        )

        pending_audits = list(state.get("pending_audit_events", []))
        pending_audits.append(
            {
                "actor_type": "POLICY_ENGINE",
                "actor_name": "deterministic-policy-gate",
                "model_name": state.get("model_name"),
                "action": "POLICY_GATE_EVALUATION",
                "output_summary": result.policy_reason,
                "confidence": result.confidence,
                "policy_result": result.policy_decision,
            }
        )

        step.set_result(
            output_data={
                "policy_decision": result.policy_decision,
                "policy_reason": result.policy_reason,
                "sensitive": result.sensitive,
                "identity_hiding": result.identity_hiding,
                "auto_resolution_allowed": result.auto_resolution_allowed,
                "human_review_required": result.human_review_required,
                "blocking_flags": result.blocking_flags,
                "ml_sensitive_flagged": result.ml_sensitive_flagged,
                "ml_sensitive_probability": result.ml_sensitive_probability,
                "confidence": result.confidence,
                "confidence_level": result.confidence_level,
            },
            attributes={
                "policy_decision": result.policy_decision,
                "policy_reason": result.policy_reason,
                "sensitive": result.sensitive,
                "identity_hiding": result.identity_hiding,
                "auto_resolution_allowed": result.auto_resolution_allowed,
                "human_review_required": result.human_review_required,
                "blocking_flags": result.blocking_flags,
                "ml_sensitive_flagged": result.ml_sensitive_flagged,
                "ml_sensitive_probability": result.ml_sensitive_probability,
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
        "ml_sensitive_flagged": result.ml_sensitive_flagged,
        "pending_audit_events": pending_audits,
    }


def route_after_policy(state: GrievanceState) -> str:
    """Short-circuit unconfirmed/incomplete/invalid cases directly to human review."""
    flags = set(state.get("blocking_flags") or [])
    if flags & {
        "CITIZEN_CONFIRMATION_REQUIRED",
        "MISSING_CRITICAL_INFORMATION",
        "CONFIDENCE_INVALID",
    }:
        return "human_review_node"
    return "retrieval_node"


def human_review_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 8A: Route sensitive, uncertain, unconfirmed, disputed, or duplicate cases."""
    _, cfg = resolve_node_runtime(config, session=session, settings=settings)
    grievance_id = state["grievance_id"]
    trace = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step(
        "routing",
        as_type="agent",
        input_data={
            "policy_decision": state.get("policy_decision"),
            "blocking_flags": state.get("blocking_flags", []),
            "sensitive": bool(state.get("sensitive", False)),
            "department_id": state.get("department_id"),
        },
    ) as step:
        pending_audits = list(state.get("pending_audit_events", []))
        pending_notifs = list(state.get("pending_notifications", []))

        final_status = (
            "AWAITING_CONFIRMATION"
            if state.get("policy_decision") == "AWAITING_CITIZEN_CONFIRMATION"
            else "HUMAN_REVIEW_REQUIRED"
        )

        pending_audits.append(
            {
                "actor_type": "AI_SYSTEM_DEMO",
                "actor_name": "langgraph-human-review-router",
                "model_name": state.get("model_name"),
                "action": "ROUTE_TO_HUMAN_REVIEW",
                "output_summary": (
                    f"Queued for mandatory human review ({final_status}). "
                    "No automatic work order or auto-closure permitted."
                ),
                "confidence": state.get("confidence"),
                "policy_result": state.get("policy_decision"),
                "tool_name": "create_mock_work_order",
                "tool_result": "BLOCKED_BY_POLICY_HUMAN_REVIEW_REQUIRED",
            }
        )

        if final_status == "HUMAN_REVIEW_REQUIRED":
            pending_notifs.append(
                {
                    "department_id": state.get("department_id"),
                    "message_summary": (
                        f"Simulated officer review alert for {grievance_id} ({final_status}). "
                        "Sensitive content withheld; external channels NOT contacted."
                    ),
                }
            )

        step.set_result(
            output_data={
                "route": "human_review_node",
                "department_id": state.get("department_id"),
                "human_review_required": True,
                "status": final_status,
            },
            attributes={
                "route": "human_review_node",
                "department_id": state.get("department_id"),
                "human_review_required": True,
            },
        )
    trace.record_span(
        "tool_authorization",
        latency_ms=0.2,
        input_data={
            "tool_name": "create_mock_work_order",
            "policy_decision": state.get("policy_decision"),
            "human_review_required": True,
        },
        output_data={
            "tool_name": "create_mock_work_order",
            "authorized": False,
            "reason": state.get("policy_decision"),
        },
        attributes={
            "tool_name": "create_mock_work_order",
            "authorized": False,
            "reason": state.get("policy_decision"),
        },
    )
    trace.record_span(
        "mock_work_order",
        latency_ms=0.1,
        input_data={"authorized": False},
        output_data={
            "work_order_created": False,
            "blocked": True,
            "reason": (
                "Sensitive, uncertain, duplicate, or human-review case "
                "cannot auto-create work order."
            ),
        },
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
        "pending_audit_events": pending_audits,
        "pending_notifications": pending_notifs,
    }
