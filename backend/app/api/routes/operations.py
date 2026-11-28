"""Root incident clustering, simulated notifications, and taluka hotspot analytics."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db.models import (
    Grievance,
    GrievanceDuplicate,
    GrievanceHistory,
    SimulatedNotification,
)
from backend.app.db.session import get_db
from backend.app.schemas.grievance import (
    HotspotOut,
    IncidentClusterOut,
    SimulatedNotificationOut,
)
from backend.app.security.auth import ActorContext, get_actor_context, require_officer
from backend.app.services.cache import get_cache
from backend.app.services.sla import calculate_sla_status

router = APIRouter(prefix="/api", tags=["operations-intelligence"])


@router.get("/incidents", response_model=list[IncidentClusterOut])
def list_incident_clusters(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_db),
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
        # Resolve representative category/taluka/locality from batch-loaded live or history rows
        cat_id: str | None = None
        taluka: str | None = None
        locality: str | None = None
        for gid in sorted(members):
            g = live_by_id.get(gid)
            if g is not None:
                cat_id = g.category_id
                if not (g.sensitive or g.identity_hiding):
                    taluka = g.taluka
                    locality = g.locality
                break
            h = hist_by_id.get(gid)
            if h is not None:
                cat_id = h.category_id
                if not (h.sensitive or h.identity_hiding):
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
    db: Session = Depends(get_db),
) -> list[SimulatedNotificationOut]:
    """List simulated department notification / mock webhook entries (never sent externally)."""
    require_officer(
        actor,
        allow_basic=True,
        detail="Operational incident & notification views require an officer role.",
    )
    stmt = select(SimulatedNotification)
    if grievance_id:
        stmt = stmt.where(SimulatedNotification.grievance_id == grievance_id)
    stmt = stmt.order_by(SimulatedNotification.created_at.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    return [
        SimulatedNotificationOut(
            id=r.id,
            grievance_id=r.grievance_id,
            department_id=r.department_id,
            channel=r.channel,
            target_placeholder=r.target_placeholder,
            mock_webhook_id=r.mock_webhook_id,
            message_summary=r.message_summary,
            is_simulated=True,
            dispatched_externally=False,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/analytics/hotspots", response_model=list[HotspotOut])
def list_taluka_hotspots(
    limit: int = Query(default=15, ge=1, le=50),
    db: Session = Depends(get_db),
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

    cached = get_cache().get_or_compute(
        f"hotspots:{db_key}",
        ttl_seconds=30,
        compute=_compute,
    )
    return [HotspotOut(**item) for item in cached[:limit]]
