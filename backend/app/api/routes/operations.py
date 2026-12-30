"""Root incident clustering, simulated notifications, and taluka hotspot analytics."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import (
    CategoryMaster,
    Grievance,
    GrievanceDuplicate,
    GrievanceHistory,
    ReviewQueueItem,
    SimulatedNotification,
    WorkOrder,
)
from backend.app.db.session import get_actor_db
from backend.app.schemas.grievance import (
    HotspotOut,
    IncidentClusterOut,
    OperationsMetricsOut,
    SimulatedNotificationOut,
)
from backend.app.security.auth import ActorContext, get_actor_context, require_officer
from backend.app.services.cache import get_cache
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.redaction import REDACTED_TEXT
from backend.app.services.sla import calculate_sla_status
from backend.app.services.sla_monitor import get_monitor_status

router = APIRouter(prefix="/api", tags=["operations-intelligence"])


@router.get("/incidents", response_model=list[IncidentClusterOut])
def list_incident_clusters(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[IncidentClusterOut]:
    """Group duplicate-linked grievances under root incidents without merging or deleting IDs."""
    require_officer(
        actor,
        allow_basic=True,
        detail="Operational incident & notification views require an officer role.",
    )
    dup_rows = db.scalars(
        select(GrievanceDuplicate).order_by(GrievanceDuplicate.duplicate_score.desc())
    ).all()
    if not dup_rows:
        return []

    # Union-find over all linked grievance IDs so transitive repeats cluster cleanly
    parent: dict[str, str] = {}

    def find(node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            # Prefer earliest chronological/lexicographical root ID
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for row in dup_rows:
        union(row.new_grievance_id, row.related_grievance_id)

    clusters: dict[str, set[str]] = defaultdict(set)
    cluster_scores: dict[str, float] = defaultdict(float)
    cluster_levels: dict[str, str] = {}
    for row in dup_rows:
        root = find(row.new_grievance_id)
        clusters[root].add(row.new_grievance_id)
        clusters[root].add(row.related_grievance_id)
        cluster_scores[root] = max(cluster_scores[root], float(row.duplicate_score))
        prev_level = cluster_levels.get(root, "NONE")
        if row.alert_level == "PROBABLE_DUPLICATE" or (
            row.alert_level == "POSSIBLE_RELATED" and prev_level == "NONE"
        ):
            cluster_levels[root] = row.alert_level

    all_member_ids = {gid for members in clusters.values() for gid in members}
    live_by_id = {
        g.grievance_id: g
        for g in db.scalars(
            select(Grievance).where(Grievance.grievance_id.in_(all_member_ids))
        ).all()
    }
    hist_by_id = {
        h.grievance_id: h
        for h in db.scalars(
            select(GrievanceHistory).where(GrievanceHistory.grievance_id.in_(all_member_ids))
        ).all()
    }

    results: list[IncidentClusterOut] = []
    for root, members in clusters.items():
        # Treat entire cluster as protected if ANY member grievance/history is sensitive
        any_protected = any(
            (live_by_id[gid].sensitive or live_by_id[gid].identity_hiding)
            for gid in members
            if gid in live_by_id
        ) or any(
            (hist_by_id[gid].sensitive or hist_by_id[gid].identity_hiding)
            for gid in members
            if gid in hist_by_id
        )
        cat_id: str | None = None
        taluka: str | None = None
        locality: str | None = None
        for gid in sorted(members):
            g = live_by_id.get(gid)
            if g is not None:
                cat_id = g.category_id
                if not any_protected:
                    taluka = g.taluka
                    locality = g.locality
                break
            h = hist_by_id.get(gid)
            if h is not None:
                cat_id = h.category_id
                if not any_protected:
                    taluka = h.broad_location_taluka
                    locality = h.broad_location_locality
                break

        results.append(
            IncidentClusterOut(
                incident_cluster_id=f"INC-{root}",
                root_grievance_id=root,
                category_id=cat_id,
                locality=locality,
                taluka=taluka,
                linked_grievance_ids=sorted(members),
                max_duplicate_score=round(cluster_scores[root], 4),
                highest_alert_level=cluster_levels.get(root, "POSSIBLE_RELATED"),
            )
        )

    results.sort(key=lambda c: c.max_duplicate_score, reverse=True)
    return results


@router.get("/notifications", response_model=list[SimulatedNotificationOut])
def list_simulated_notifications(
    grievance_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[SimulatedNotificationOut]:
    """List simulated department notification / mock webhook entries (never sent externally)."""
    role = require_officer(
        actor,
        allow_basic=True,
        detail="Operational incident & notification views require an officer role.",
    )
    stmt = select(SimulatedNotification)
    if grievance_id:
        stmt = stmt.where(SimulatedNotification.grievance_id == grievance_id)
    stmt = stmt.order_by(SimulatedNotification.created_at.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    if not rows:
        return []
    gids = {r.grievance_id for r in rows}
    grievances_by_id = {
        g.grievance_id: g
        for g in db.scalars(select(Grievance).where(Grievance.grievance_id.in_(gids))).all()
    }
    mask_basic = role == "officer_basic"
    outs: list[SimulatedNotificationOut] = []
    for r in rows:
        g = grievances_by_id.get(r.grievance_id)
        is_prot = bool(g is not None and (g.sensitive or g.identity_hiding))
        summary = REDACTED_TEXT if (mask_basic and is_prot) else r.message_summary
        outs.append(
            SimulatedNotificationOut(
                id=r.id,
                grievance_id=r.grievance_id,
                department_id=r.department_id,
                channel=r.channel,
                target_placeholder=r.target_placeholder,
                mock_webhook_id=r.mock_webhook_id,
                message_summary=summary,
                is_simulated=True,
                dispatched_externally=False,
                created_at=r.created_at,
            )
        )
    return outs


@router.get("/analytics/hotspots", response_model=list[HotspotOut])
def list_taluka_hotspots(
    limit: int = Query(default=15, ge=1, le=50),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[HotspotOut]:
    """Aggregate synthetic history + live grievances into taluka/locality SLA hotspots."""
    db_key = str(db.bind.url) if db.bind is not None else "default"

    def _compute() -> list[dict[str, object]]:
        now = datetime.now(UTC)
        buckets: dict[tuple[str, str, str], dict[str, object]] = {}

        def _get_bucket(tal: str, loc: str, cat: str) -> dict[str, object]:
            key = (tal, loc, cat)
            if key not in buckets:
                buckets[key] = {
                    "total": 0,
                    "open": 0,
                    "overdue": 0,
                    "repeats": 0,
                    "sla_sum": 0,
                }
            return buckets[key]

        for h in db.scalars(select(GrievanceHistory)).all():
            if h.sensitive or h.identity_hiding:
                continue
            b = _get_bucket(h.broad_location_taluka, h.broad_location_locality, h.category_id)
            b["total"] = int(b["total"]) + 1  # type: ignore[call-overload]
            b["sla_sum"] = int(b["sla_sum"]) + int(h.sla_days)  # type: ignore[call-overload]
            if h.status in {"Submitted", "In Progress"}:
                b["open"] = int(b["open"]) + 1  # type: ignore[call-overload]
                sub_dt = datetime.combine(h.submission_date, datetime.min.time(), tzinfo=UTC)
                _, _, risk = calculate_sla_status(
                    submission_date=sub_dt, sla_days=h.sla_days, reference_now=now
                )
                if risk == "OVERDUE":
                    b["overdue"] = int(b["overdue"]) + 1  # type: ignore[call-overload]

        dup_counts = {
            gid: cnt
            for gid, cnt in db.execute(
                select(
                    GrievanceDuplicate.new_grievance_id,
                    func.count(GrievanceDuplicate.id),
                ).group_by(GrievanceDuplicate.new_grievance_id)
            ).all()
        }

        for g in db.scalars(select(Grievance)).all():
            if (
                g.sensitive
                or g.identity_hiding
                or not g.taluka
                or not g.locality
                or not g.category_id
            ):
                continue
            b = _get_bucket(g.taluka, g.locality, g.category_id)
            b["total"] = int(b["total"]) + 1  # type: ignore[call-overload]
            b["sla_sum"] = int(b["sla_sum"]) + int(g.sla_days or 5)  # type: ignore[call-overload]
            if g.status not in {"RESOLVED", "CLOSED"}:
                b["open"] = int(b["open"]) + 1  # type: ignore[call-overload]
            if g.sla_risk == "OVERDUE":
                b["overdue"] = int(b["overdue"]) + 1  # type: ignore[call-overload]
            b["repeats"] = int(b["repeats"]) + int(dup_counts.get(g.grievance_id, 0))  # type: ignore[call-overload]

        hotspots: list[HotspotOut] = []
        for (tal, loc, cat), counts in buckets.items():
            total = int(counts["total"])  # type: ignore[call-overload]
            open_c = int(counts["open"])  # type: ignore[call-overload]
            overdue = int(counts["overdue"])  # type: ignore[call-overload]
            repeats = int(counts["repeats"])  # type: ignore[call-overload]
            avg_sla = round(int(counts["sla_sum"]) / max(total, 1), 1)  # type: ignore[call-overload]
            risk_label = (
                "HIGH"
                if (overdue >= 2 or repeats >= 1 or open_c >= 3)
                else "MODERATE"
                if (overdue == 1 or open_c >= 1)
                else "LOW"
            )
            hotspots.append(
                HotspotOut(
                    taluka=tal,
                    locality=loc,
                    category_id=cat,
                    total_cases=total,
                    open_cases=open_c,
                    overdue_cases=overdue,
                    repeat_links=repeats,
                    avg_sla_days=avg_sla,
                    hotspot_risk=risk_label,
                )
            )

        hotspots.sort(
            key=lambda x: (x.overdue_cases * 3 + x.repeat_links * 2 + x.open_cases, x.total_cases),
            reverse=True,
        )
        return [h.model_dump() for h in hotspots]

    actor_scope = (
        "privileged"
        if actor.role in {"officer", "officer_basic", "admin"}
        else f"{actor.role}:{actor.user_id}"
    )
    cached = get_cache().get_or_compute(
        f"hotspots:{db_key}:{actor_scope}",
        ttl_seconds=30,
        compute=_compute,
    )
    return [HotspotOut(**item) for item in cached[:limit]]


@router.get("/operations/metrics", response_model=OperationsMetricsOut)
@router.get("/analytics/metrics", response_model=OperationsMetricsOut)
def get_operations_metrics(
    db: Session = Depends(get_actor_db),
) -> OperationsMetricsOut:
    """Return SQL-aggregated operational KPIs across intake, routing, SLA, and circuit breaker."""
    settings = get_settings()
    cutoff_24h = datetime.now(UTC) - timedelta(hours=24)

    agg = db.execute(
        select(
            func.count(Grievance.grievance_id),
            func.sum(case((Grievance.submission_date >= cutoff_24h, 1), else_=0)),
            func.sum(
                case(
                    (
                        (Grievance.work_order_created.is_(True))
                        & (Grievance.human_review_required.is_(False)),
                        1,
                    ),
                    else_=0,
                )
            ),
            func.sum(case((Grievance.sla_risk == "OVERDUE", 1), else_=0)),
        )
    ).one()
    total_grievances = int(agg[0] or 0)
    intake_24h = int(agg[1] or 0)
    auto_routed = int(agg[2] or 0)
    sla_breach = int(agg[3] or 0)

    human_review_pending = int(
        db.scalar(
            select(func.count())
            .select_from(ReviewQueueItem)
            .where(ReviewQueueItem.review_status == "PENDING")
        )
        or 0
    )
    work_orders_created = int(db.scalar(select(func.count()).select_from(WorkOrder)) or 0)
    duplicate_flagged_count = int(
        db.scalar(select(func.count(func.distinct(GrievanceDuplicate.new_grievance_id)))) or 0
    )

    cat_names = {
        c.category_id: c.subcategory for c in db.scalars(select(CategoryMaster)).all()
    }
    top_cat_rows = db.execute(
        select(Grievance.category_id, func.count(Grievance.grievance_id).label("cnt"))
        .where(Grievance.category_id.is_not(None))
        .group_by(Grievance.category_id)
        .order_by(func.count(Grievance.grievance_id).desc())
        .limit(5)
    ).all()
    top_categories = [
        {
            "category_id": cid,
            "subcategory": cat_names.get(str(cid), str(cid)),
            "count": int(cnt),
        }
        for cid, cnt in top_cat_rows
        if cid
    ]

    denom = max(total_grievances, 1)
    cb = get_circuit_breaker()
    mon = get_monitor_status()
    return OperationsMetricsOut(
        total_grievances=total_grievances,
        intake_last_24h=intake_24h,
        auto_routed_count=auto_routed,
        auto_routed_pct=round((auto_routed / denom) * 100.0, 1) if total_grievances else 0.0,
        human_review_pending=human_review_pending,
        sla_breach_count=sla_breach,
        sla_breach_rate_pct=round((sla_breach / denom) * 100.0, 1) if total_grievances else 0.0,
        duplicate_flagged_count=duplicate_flagged_count,
        duplicate_rate_pct=(
            round((duplicate_flagged_count / denom) * 100.0, 1) if total_grievances else 0.0
        ),
        work_orders_created=work_orders_created,
        top_categories=top_categories,
        circuit_breaker=cb.state,
        llm_mode=settings.active_llm_mode,
        sla_monitor_running=bool(mon.get("running", False)),
    )
