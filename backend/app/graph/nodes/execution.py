"""Execution & shared persistence nodes: department routing, work orders, and finalizer."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.db.models import (
    CategoryMaster,
    DepartmentDirectory,
    Grievance,
    GrievanceDuplicate,
    ReviewQueueItem,
    SlaPrediction,
)
from backend.app.graph.nodes.intake import resolve_node_runtime
from backend.app.graph.state import GrievanceState
from backend.app.observability.langfuse_client import SpanTimer, TraceSession
from backend.app.services.audit import append_audit_event as _record_audit
from backend.app.services.cache import get_cache
from backend.app.services.rag import index_live_grievance_embedding
from backend.app.services.work_orders import (
    issue_simulated_work_order,
    record_simulated_notification,
)


def routing_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 8B-1: Resolve responsible department from DB category_master -> department_directory."""
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step(
        "routing",
        as_type="agent",
        input_data={
            "category_id": state.get("category_id"),
            "policy_decision": state.get("policy_decision"),
            "priority": state.get("priority"),
            "fallback_department_id": state.get("department_id"),
        },
    ) as step:
        cat = (
            db_session.get(CategoryMaster, state["category_id"])
            if state.get("category_id")
            else None
        )
        dept = (
            db_session.get(DepartmentDirectory, cat.responsible_department_id)
            if cat
            else None
        )
        dept_id = dept.department_id if dept else state.get("department_id")
        dept_name = dept.department_name if dept else state.get("department_assigned")
        officer_rec = bool(state.get("officer_review_recommended", False))

        step.set_result(
            output_data={
                "route": "routine_controlled_action",
                "department_id": dept_id,
                "department_name": dept_name,
                "officer_review_recommended": officer_rec,
            },
            attributes={
                "route": "routine_controlled_action",
                "department_id": dept_id,
                "department_name": dept_name,
                "officer_review_recommended": officer_rec,
            },
        )
    return {
        **state,
        "department_id": dept_id,
        "department_assigned": dept_name,
    }


def action_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 8B-2: Authorize simulated work order for HIGH-confidence ROUTINE_ELIGIBLE cases."""
    _, cfg = resolve_node_runtime(config, session=session, settings=settings)
    grievance_id = state["grievance_id"]
    trace = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step(
        "tool_authorization",
        as_type="tool",
        input_data={
            "tool_name": "create_mock_work_order",
            "citizen_confirmed": bool(state.get("citizen_confirmed", False)),
            "confidence_level": state.get("confidence_level"),
            "policy_decision": state.get("policy_decision"),
            "sensitive": bool(state.get("sensitive", False)),
            "human_review_required": bool(state.get("human_review_required", False)),
            "department_id": state.get("department_id"),
        },
    ) as step:
        can_create_wo = (
            bool(state.get("citizen_confirmed", False))
            and not bool(state.get("sensitive", False))
            and not bool(state.get("identity_hiding", False))
            and not bool(state.get("ml_sensitive_flagged", False))
            and not bool(state.get("disputed", False))
            and not bool(state.get("human_review_required", False))
            and state.get("confidence_level") == "HIGH"
            and state.get("policy_decision") == "ROUTINE_ELIGIBLE"
            and bool(state.get("department_id"))
        )

        final_status = (
            "SIMULATED_WORK_ORDER_CREATED" if can_create_wo else "HUMAN_REVIEW_REQUIRED"
        )
        step.set_result(
            output_data={
                "tool_name": "create_mock_work_order",
                "authorized": can_create_wo,
                "policy_decision": state.get("policy_decision"),
                "final_status": final_status,
            },
            attributes={
                "tool_name": "create_mock_work_order",
                "authorized": can_create_wo,
                "policy_decision": state.get("policy_decision"),
            },
        )
    if not can_create_wo:
        trace.record_span(
            "mock_work_order",
            latency_ms=0.1,
            input_data={"authorized": False, "policy_decision": state.get("policy_decision")},
            output_data={
                "work_order_created": False,
                "blocked": True,
                "is_simulated": True,
                "external_contact_called": False,
            },
            attributes={
                "work_order_created": False,
                "blocked": True,
                "is_simulated": True,
                "external_contact_called": False,
            },
        )
    return {
        **state,
        "work_order_created": can_create_wo,
        "work_order_id": None,
        "status": final_status,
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
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 9: Atomic unit-of-work finalizer flushing Grievance first, then dependents."""
    timer = SpanTimer()
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    grievance_id = state["grievance_id"]
    final_status = state.get("status", "HUMAN_REVIEW_REQUIRED")
    audit_ids = list(state.get("audit_event_ids", []))
    sub_dt = datetime.fromisoformat(
        state.get("submission_date") or datetime.now(UTC).isoformat()
    )

    # 1. Flush parent Grievance row first so all FK-constrained children succeed atomically
    row = _persist_grievance_record(db_session, state, status=final_status)

    # 2. Persist buffered AuditLog events and SimulatedNotifications
    for ev in state.get("pending_audit_events", []):
        aud_id = _record_audit(
            db_session,
            grievance_id=grievance_id,
            actor_type=str(ev["actor_type"]),
            actor_name=str(ev["actor_name"]),
            action=str(ev["action"]),
            output_summary=str(ev["output_summary"]),
            model_name=ev.get("model_name"),
            confidence=ev.get("confidence"),
            policy_result=ev.get("policy_result"),
            tool_name=ev.get("tool_name"),
            tool_result=ev.get("tool_result"),
        )
        audit_ids.append(aud_id)

    for notif in state.get("pending_notifications", []):
        dept_id = notif.get("department_id")
        dept_obj = db_session.get(DepartmentDirectory, dept_id) if dept_id else None
        record_simulated_notification(
            db_session,
            grievance_id=grievance_id,
            department=dept_obj,
            message_summary=str(notif["message_summary"]),
        )

    cat = (
        db_session.get(CategoryMaster, state["category_id"])
        if state.get("category_id")
        else None
    )

    trace = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=state.get("trace_id"),
        settings=cfg,
    )

    # 3. Create simulated WorkOrder only when authorized on HIGH-confidence routine path
    work_order_id = state.get("work_order_id")
    if bool(state.get("work_order_created", False)) and state.get("department_id"):
        with trace.observe_step(
            "mock_work_order",
            as_type="tool",
            input_data={
                "grievance_id": grievance_id,
                "department_id": str(state["department_id"]),
                "category_id": state.get("category_id"),
                "authorized": True,
            },
        ) as wo_step:
            work_order_id, wo_aud_id = issue_simulated_work_order(
                db_session,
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
            if wo_aud_id:
                audit_ids.append(wo_aud_id)
            wo_step.set_result(
                output_data={
                    "work_order_created": True,
                    "work_order_id": work_order_id,
                    "is_simulated": True,
                    "external_contact_called": False,
                },
                attributes={
                    "work_order_created": True,
                    "work_order_id": work_order_id,
                    "is_simulated": True,
                    "external_contact_called": False,
                },
            )

    # 4. Persist duplicates, SLA prediction, review queue item, and live RAG embedding
    _persist_duplicates_and_alerts(db_session, state, audit_ids)

    if state.get("sla_days") and state.get("due_date"):
        due_dt = datetime.fromisoformat(str(state["due_date"]))
        remaining = (due_dt - datetime.now(UTC)).total_seconds() / 86400.0
        db_session.add(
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
        existing_rev = db_session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.grievance_id == grievance_id)
        ).one_or_none()
        if existing_rev is None:
            db_session.add(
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

    index_live_grievance_embedding(
        db_session,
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
    db_session.commit()
    get_cache().invalidate_prefix("hotspots:", settings=cfg)

    trace.record_span(
        "final_status",
        latency_ms=max(0.2, timer.elapsed_ms()),
        input_data={
            "grievance_id": grievance_id,
            "work_order_id": work_order_id,
            "department_id": state.get("department_id"),
            "sla_risk": state.get("sla_risk"),
        },
        output_data={
            "status": final_status,
            "policy_decision": state.get("policy_decision"),
            "confidence": state.get("confidence"),
            "confidence_level": state.get("confidence_level"),
            "human_override": False,
            "audit_event_count": len(audit_ids),
        },
        attributes={
            "status": final_status,
            "policy_decision": state.get("policy_decision"),
            "confidence": state.get("confidence"),
            "confidence_level": state.get("confidence_level"),
            "human_override": False,
        },
    )
    trace.finish()
    return {
        **state,
        "work_order_id": work_order_id,
        "audit_event_ids": audit_ids,
        "pending_audit_events": [],
        "pending_notifications": [],
    }


def serialize_state_for_checkpoint(state: GrievanceState) -> dict[str, Any]:
    """Ensure checkpoint JSON is strictly serializable."""
    return {
        k: v
        for k, v in state.items()
        if k != "confidence_override" or v is None or isinstance(v, (str, int, float, bool))
    }
