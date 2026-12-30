"""Extensions 06 & 07: Recurring root-cause analytics, dispute reopening, multi-tier escalation."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import (
    CategoryMaster,
    EscalationTier,
    Grievance,
    GrievanceDuplicate,
    GrievanceHistory,
    ReviewQueueItem,
)
from backend.app.security.auth import ActorContext
from backend.app.services.audit import append_audit_event
from backend.app.services.email_notifications import notify_grievance_event

ESCALATION_TIER_CONFIG: dict[int, dict[str, Any]] = {
    1: {
        "label": "Tier 1 · Department Supervisor",
        "to_role": "officer",
        "status": "ESCALATED_TO_SUPERVISOR",
        "sla_hours": 48,
    },
    2: {
        "label": "Tier 2 · Senior Officer",
        "to_role": "officer",
        "status": "ESCALATED_TO_SENIOR_OFFICER",
        "sla_hours": 24,
    },
    3: {
        "label": "Tier 3 · Municipal Administrator",
        "to_role": "admin",
        "status": "HUMAN_INTERVENTION_REQUIRED",
        "sla_hours": 12,
    },
}


def compute_recurring_analytics(db: Session) -> dict[str, Any]:
    """Compute real DB-driven recurring root-cause analytics (masks sensitive text)."""
    area_counts: Counter[str] = Counter()
    dept_counts: Counter[str] = Counter()
    cat_counts: Counter[str] = Counter()
    monthly_counts: Counter[str] = Counter()
    area_cat: dict[tuple[str, str], int] = defaultdict(int)

    total_public = 0
    for h in db.scalars(select(GrievanceHistory)).all():
        if h.sensitive or h.identity_hiding:
            continue
        total_public += 1
        area_counts[f"{h.broad_location_locality}, {h.broad_location_taluka}"] += 1
        dept_counts[h.department_id] += 1
        cat_counts[h.category_id] += 1
        if h.submission_date:
            monthly_counts[h.submission_date.strftime("%Y-%m")] += 1
        area_cat[(h.broad_location_taluka, h.category_id)] += 1

    for g in db.scalars(select(Grievance)).all():
        if g.sensitive or g.identity_hiding:
            continue
        total_public += 1
        if g.taluka or g.locality:
            area_counts[f"{g.locality or 'Unknown'}, {g.taluka or 'Unknown'}"] += 1
        if g.department_id:
            dept_counts[g.department_id] += 1
        if g.category_id:
            cat_counts[g.category_id] += 1
        if g.submission_date:
            monthly_counts[g.submission_date.strftime("%Y-%m")] += 1
        if g.taluka and g.category_id:
            area_cat[(g.taluka, g.category_id)] += 1

    duplicate_links = len(db.scalars(select(GrievanceDuplicate)).all())
    recurring_issues = [
        {"taluka": t, "category_id": c, "count": cnt}
        for (t, c), cnt in sorted(area_cat.items(), key=lambda x: x[1], reverse=True)
        if cnt >= 3
    ][:10]

    return {
        "total_analyzed_public_records": total_public,
        "duplicate_link_count": duplicate_links,
        "by_area": [{"area": k, "count": v} for k, v in area_counts.most_common(10)],
        "by_department": [{"department_id": k, "count": v} for k, v in dept_counts.most_common(10)],
        "by_category": [{"category_id": k, "count": v} for k, v in cat_counts.most_common(10)],
        "monthly_trend": [
            {"month": k, "count": v} for k, v in sorted(monthly_counts.items())[-12:]
        ],
        "recurring_infrastructure_issues": recurring_issues,
    }


def escalate_grievance_tier(
    db: Session,
    *,
    grievance_id: str,
    reason: str,
    actor: ActorContext,
    target_tier: int | None = None,
    settings: Settings | None = None,
) -> EscalationTier:
    """Escalate grievance to the next or requested tier with deadline and email alerts."""
    grv = db.get(Grievance, grievance_id)
    if grv is None:
        raise LookupError(f"Grievance '{grievance_id}' not found.")
    if not reason.strip():
        raise ValueError("Escalation reason is required.")

    existing = list(
        db.scalars(
            select(EscalationTier)
            .where(EscalationTier.grievance_id == grievance_id)
            .order_by(EscalationTier.tier_level.desc())
        ).all()
    )
    current_max = existing[0].tier_level if existing else 0
    tier_lvl = target_tier if target_tier in ESCALATION_TIER_CONFIG else min(current_max + 1, 3)
    cfg_tier = ESCALATION_TIER_CONFIG[tier_lvl]

    cat = db.get(CategoryMaster, grv.category_id) if grv.category_id else None
    base_hours = int(cfg_tier["sla_hours"])
    sla_hours = min(base_hours, int(cat.sla_days) * 24) if cat else base_hours
    deadline = datetime.now(UTC) + timedelta(hours=max(sla_hours, 1))

    prev_status = grv.status
    grv.status = cfg_tier["status"]
    grv.human_review_required = True
    grv.priority = "HIGH" if tier_lvl < 3 else "CRITICAL"

    tier_row = EscalationTier(
        id=f"ESC-{uuid4().hex[:10].upper()}",
        grievance_id=grievance_id,
        tier_level=tier_lvl,
        tier_label=cfg_tier["label"],
        escalated_from_role=actor.role,
        escalated_to_role=cfg_tier["to_role"],
        reason=reason.strip()[:1000],
        previous_status=prev_status,
        deadline_at=deadline,
        triggered_by=actor.user_id,
    )
    db.add(tier_row)

    existing_rq = db.scalars(
        select(ReviewQueueItem).where(ReviewQueueItem.grievance_id == grievance_id)
    ).first()
    if existing_rq is None:
        db.add(
            ReviewQueueItem(
                id=f"REV-{uuid4().hex[:12].upper()}",
                grievance_id=grievance_id,
                reason=f"{cfg_tier['label']}: {reason.strip()[:300]}",
                priority="HIGH",
                sensitive=grv.sensitive,
                identity_hiding=grv.identity_hiding,
                confidence=grv.confidence,
                confidence_level=grv.confidence_level,
                review_status="PENDING",
            )
        )
    else:
        existing_rq.review_status = "PENDING"
        existing_rq.priority = "HIGH"
        existing_rq.reason = f"{cfg_tier['label']}: {reason.strip()[:300]}"

    append_audit_event(
        db,
        grievance=grv,
        grievance_id=grievance_id,
        actor_type="OFFICER" if actor.role in {"officer", "admin"} else "CITIZEN",
        actor_name=actor.user_id,
        action=f"ESCALATED_TIER_{tier_lvl}",
        output_summary=(
            f"Escalated from {prev_status} to {cfg_tier['label']}: {reason.strip()[:200]}"
        ),
        tool_name="escalate_grievance_tier",
    )
    db.commit()
    db.refresh(tier_row)

    cfg = settings or get_settings()
    try:
        notify_grievance_event(
            grievance_id=grievance_id,
            citizen_event="GRIEVANCE_ESCALATED",
            officer_event="ESCALATION_ALERT",
            admin_event="ADMIN_CRITICAL_ESCALATION" if tier_lvl >= 2 else None,
            event_version=f"tier:{tier_lvl}:{tier_row.id}",
            settings=cfg,
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Escalation email hook skipped: %s", exc)
    return tier_row


def reopen_grievance(
    db: Session,
    *,
    grievance_id: str,
    reason: str,
    actor: ActorContext,
    settings: Settings | None = None,
) -> EscalationTier:
    """Reopen a resolved/closed/disputed grievance preserving previous resolution history."""
    grv = db.get(Grievance, grievance_id)
    if grv is None:
        raise LookupError(f"Grievance '{grievance_id}' not found.")
    if actor.role == "citizen" and grv.citizen_id != actor.user_id:
        raise PermissionError("Only the owning citizen or an officer may reopen this grievance.")
    grv.disputed = True
    grv.status = "REOPENED_ESCALATED"
    return escalate_grievance_tier(
        db,
        grievance_id=grievance_id,
        reason=f"Reopened grievance: {reason.strip()}",
        actor=actor,
        target_tier=2,
        settings=settings,
    )


def list_escalations(db: Session, grievance_id: str) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(EscalationTier)
        .where(EscalationTier.grievance_id == grievance_id)
        .order_by(EscalationTier.created_at.desc())
    ).all()
    return [
        {
            "id": r.id,
            "grievance_id": r.grievance_id,
            "tier_level": r.tier_level,
            "tier_label": r.tier_label,
            "escalated_from_role": r.escalated_from_role,
            "escalated_to_role": r.escalated_to_role,
            "reason": r.reason,
            "previous_status": r.previous_status,
            "deadline_at": r.deadline_at,
            "triggered_by": r.triggered_by,
            "created_at": r.created_at,
        }
        for r in rows
    ]
