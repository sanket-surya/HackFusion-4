"""Enrichment nodes: RAG retrieval, duplicate/surge detection, SLA prediction & routing."""

from __future__ import annotations

from datetime import UTC, datetime

from langchain_core.runnables import RunnableConfig
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.graph.nodes.intake import resolve_node_runtime
from backend.app.graph.state import GrievanceState
from backend.app.observability.langfuse_client import TraceSession
from backend.app.services.duplicates import detect_cluster_surge, detect_duplicate_candidates
from backend.app.services.rag import retrieve_supporting_cases
from backend.app.services.sla import compute_category_sla, count_overdue_related_history


def retrieval_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 5: Hybrid Case Memory / RAG retrieval (supporting evidence only)."""
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    is_protected = bool(
        state.get("sensitive")
        or state.get("identity_hiding")
        or state.get("ml_sensitive_flagged")
    )
    query_text = (
        f"{state.get('subcategory') or ''} {state.get('taluka') or ''}".strip()
        if is_protected
        else (state.get("description") or state["original_text"])
    )
    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step(
        "retrieval",
        as_type="retriever",
        input_data={
            "category_id": state.get("category_id"),
            "protected_mode": is_protected,
            "top_k": 5,
            "query_preview": "[PROTECTED]" if is_protected else (query_text or "")[:200],
        },
    ) as step:
        cases = retrieve_supporting_cases(
            db_session,
            query_text=query_text or state["original_text"],
            category_id=state.get("category_id"),
            taluka=None if is_protected else state.get("taluka"),
            locality=None if is_protected else state.get("locality"),
            top_k=5,
            exclude_grievance_id=state["grievance_id"],
            settings=cfg,
        )
        retrieved_ids = [str(c["grievance_id"]) for c in cases]
        top_similarity = cases[0]["similarity"] if cases else 0.0
        step.set_result(
            output_data={
                "result_count": len(cases),
                "retrieved_ids": retrieved_ids,
                "top_similarity": top_similarity,
                "note": "Supporting evidence only. Not a final decision.",
            },
            attributes={
                "retrieved_ids": retrieved_ids,
                "result_count": len(cases),
                "top_similarity": top_similarity,
                "note": "Supporting evidence only. Not a final decision.",
            },
        )
    return {**state, "retrieved_cases": cases}


def duplicate_detection_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 6: Non-destructive duplicate scoring + chronic cluster-surge escalation."""
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    is_protected = bool(
        state.get("sensitive")
        or state.get("identity_hiding")
        or state.get("ml_sensitive_flagged")
    )
    sub_dt = datetime.fromisoformat(
        state.get("submission_date") or datetime.now(UTC).isoformat()
    )
    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step(
        "duplicate_detection",
        as_type="evaluator",
        input_data={
            "grievance_id": state["grievance_id"],
            "category_id": state.get("category_id"),
            "location": "[PROTECTED]" if is_protected else state.get("location"),
            "protected_skip": is_protected,
        },
    ) as step:
        if is_protected:
            matches: list[dict[str, object]] = []
            max_score = 0.0
            surge = False
            surge_count = 0
        else:
            matches, max_score = detect_duplicate_candidates(
                db_session,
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
                db_session,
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
        pending_audits = list(state.get("pending_audit_events", []))

        if max_score >= 0.85 and policy_decision in {
            "ROUTINE_ELIGIBLE",
            "OFFICER_REVIEW_RECOMMENDED",
        }:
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
                f"{policy_reason} Possible related case warning "
                f"(score={max_score:.2f} in 0.65..0.84); "
                "officer review recommended while preserving both grievance IDs."
            ).strip()

        if surge:
            rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
            if rank.get(priority, 1) < 2:
                priority = "HIGH"
            pending_audits.append(
                {
                    "actor_type": "AI_SYSTEM_DEMO",
                    "actor_name": "cluster-surge-detector",
                    "action": "CLUSTER_SURGE_ALERT",
                    "output_summary": (
                        f"Detected {surge_count} recent grievances in same locality/category "
                        f"(30d window); escalated priority to {priority}."
                    ),
                    "confidence": state.get("confidence"),
                    "policy_result": policy_decision,
                    "tool_name": "detect_cluster_surge",
                    "tool_result": f"SURGE:{surge_count}",
                }
            )

        possible_dup_ids = [str(m["related_grievance_id"]) for m in matches]
        alert_levels = [str(m["alert_level"]) for m in matches]
        step.set_result(
            output_data={
                "duplicate_score": max_score,
                "possible_duplicate_ids": possible_dup_ids,
                "alert_levels": alert_levels,
                "cluster_surge": surge,
                "policy_decision": policy_decision,
                "priority": priority,
                "silent_merge_prevented": True,
            },
            attributes={
                "duplicate_score": max_score,
                "possible_duplicate_ids": possible_dup_ids,
                "alert_levels": alert_levels,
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
        "pending_audit_events": pending_audits,
    }


def sla_prediction_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 7: Compute SLA due date and risk from category_master.sla_days."""
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    sub_dt = datetime.fromisoformat(
        state.get("submission_date") or datetime.now(UTC).isoformat()
    )
    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step(
        "sla_prediction",
        as_type="evaluator",
        input_data={
            "category_id": state.get("category_id"),
            "fallback_sla_days": int(state.get("sla_days") or 5),
            "submission_date": sub_dt.isoformat(),
        },
    ) as step:
        sla_info = compute_category_sla(
            db_session,
            category_id=state.get("category_id"),
            submission_date=sub_dt,
            fallback_sla_days=int(state.get("sla_days") or 5),
        )
        sla_days = sla_info["sla_days"]
        due_dt = sla_info["due_date"]
        remaining_days = sla_info["remaining_days"]
        sla_risk = sla_info["sla_risk"]
        overdue_history = count_overdue_related_history(
            db_session, category_id=state.get("category_id"), locality=state.get("locality")
        )

        pending_audits = list(state.get("pending_audit_events", []))
        if sla_risk in {"AT_RISK", "OVERDUE"} or overdue_history > 0:
            pending_audits.append(
                {
                    "actor_type": "AI_SYSTEM_DEMO",
                    "actor_name": "sla-prediction-engine",
                    "action": "CREATE_SLA_ALERT",
                    "output_summary": (
                        f"Demo SLA prediction={sla_risk} (sla_days={sla_days}, "
                        f"remaining_days={remaining_days}, "
                        f"related_overdue_history={overdue_history}). Recommendation only."
                    ),
                    "confidence": state.get("confidence"),
                    "policy_result": state.get("policy_decision"),
                    "tool_name": "create_sla_alert",
                    "tool_result": f"ALERT:{sla_risk}",
                }
            )

        step.set_result(
            output_data={
                "sla_days": sla_days,
                "due_date": due_dt.isoformat(),
                "remaining_days": remaining_days,
                "sla_risk": sla_risk,
                "related_overdue_history": overdue_history,
                "is_recommendation": True,
            },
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
        "pending_audit_events": pending_audits,
    }


def route_after_retrieval(state: GrievanceState) -> str:
    """Skip duplicate detection on protected cases; go straight to SLA prediction."""
    if (
        bool(state.get("sensitive"))
        or bool(state.get("identity_hiding"))
        or bool(state.get("ml_sensitive_flagged"))
    ):
        return "sla_prediction_node"
    return "duplicate_detection_node"


def route_after_enrichment(state: GrievanceState) -> str:
    """Only HIGH-confidence ROUTINE_ELIGIBLE cases with duplicate_score < 0.85 auto-route."""
    if (
        state.get("policy_decision") == "ROUTINE_ELIGIBLE"
        and state.get("confidence_level") == "HIGH"
        and not bool(state.get("human_review_required", False))
        and float(state.get("duplicate_score", 0.0)) < 0.85
    ):
        return "routing_node"
    return "human_review_node"
