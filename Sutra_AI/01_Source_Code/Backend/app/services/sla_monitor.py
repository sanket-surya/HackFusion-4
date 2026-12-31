"""Background SLA monitor — recomputes sla_risk for active grievances every 15 minutes.

Runs as an APScheduler BackgroundScheduler wired into the FastAPI lifespan.
On every tick:
  1. Loads grievances whose status indicates they are still being worked on.
  2. Recomputes sla_risk using category_master.sla_days via calculate_sla_status().
  3. Writes DB UPDATE + AuditLog only when risk actually escalates.
  4. Invalidates the hotspots cache prefix on any update.
  5. Exposes get_monitor_status() so the health endpoint can report last_run + overdue_count.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import Settings, get_settings
from backend.app.db.models import CategoryMaster, Grievance
from backend.app.db.session import system_rls_context
from backend.app.services.audit import append_audit_event
from backend.app.services.cache import get_cache
from backend.app.services.email_notifications import notify_grievance_event
from backend.app.services.sla import calculate_sla_status

logger = logging.getLogger(__name__)

# Statuses that mean the grievance is still active and SLA is ticking
_ACTIVE_STATUSES = {
    "SIMULATED_WORK_ORDER_CREATED",
    "ROUTED_OFFICER_REVIEW_RECOMMENDED",
    "IN_PROGRESS",
    "OFFICER_APPROVED",
    "HUMAN_REVIEW_REQUIRED",
    "CONFIRMED",
}

# Risk escalation order — only escalate, never silently downgrade
_RISK_RANK = {"ON_TRACK": 0, "AT_RISK": 1, "OVERDUE": 2}

# ---------------------------------------------------------------------------
# Shared mutable monitor state (protected by _STATUS_LOCK)
# ---------------------------------------------------------------------------
_STATUS_LOCK = threading.Lock()
_monitor_status: dict[str, Any] = {
    "running": False,
    "last_run": None,
    "last_checked": 0,
    "last_updated": 0,
    "overdue_count": 0,
}


def get_monitor_status() -> dict[str, Any]:
    """Return a snapshot of the last SLA monitor tick (safe to call from health endpoint)."""
    with _STATUS_LOCK:
        return dict(_monitor_status)


# ---------------------------------------------------------------------------
# Core tick logic
# ---------------------------------------------------------------------------


def _run_sla_monitor_tick(
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> None:
    """Single monitor tick — called by APScheduler every 15 minutes."""
    now = datetime.now(UTC)
    checked = updated = overdue = 0
    escalated_events: list[tuple[str, str]] = []

    try:
        with session_factory() as session, system_rls_context(session):
            cat_sla_map = {
                c.category_id: int(c.sla_days)
                for c in session.scalars(select(CategoryMaster)).all()
            }
            stmt = select(Grievance).where(Grievance.status.in_(_ACTIVE_STATUSES))
            grievances = session.scalars(stmt).all()
            checked = len(grievances)

            for grv in grievances:
                if grv.submission_date is None or grv.category_id is None:
                    continue

                sla_days = cat_sla_map.get(grv.category_id, int(grv.sla_days or 5))

                sub_dt = (
                    grv.submission_date
                    if grv.submission_date.tzinfo is not None
                    else grv.submission_date.replace(tzinfo=UTC)
                )
                _, _, new_risk = calculate_sla_status(
                    submission_date=sub_dt,
                    sla_days=sla_days,
                    reference_now=now,
                )

                if new_risk == "OVERDUE":
                    overdue += 1

                old_risk = grv.sla_risk or "ON_TRACK"
                # Only escalate (ON_TRACK→AT_RISK, AT_RISK→OVERDUE); never silently downgrade
                if _RISK_RANK.get(new_risk, 0) > _RISK_RANK.get(old_risk, 0):
                    grv.sla_risk = new_risk
                    append_audit_event(
                        session,
                        grievance=grv,
                        grievance_id=grv.grievance_id,
                        actor_type="AI_SYSTEM_DEMO",
                        actor_name="sla-background-monitor",
                        action="SLA_RISK_ESCALATION",
                        output_summary=(
                            f"SLA risk escalated {old_risk} → {new_risk} "
                            f"(sla_days={sla_days}, category={grv.category_id}). "
                            "Recommendation only."
                        ),
                        confidence=grv.confidence,
                        policy_result=grv.policy_decision,
                        tool_name="sla_monitor",
                        tool_result=f"ESCALATED:{old_risk}->{new_risk}",
                    )
                    escalated_events.append((grv.grievance_id, new_risk))
                    updated += 1

            if updated > 0:
                session.commit()
                get_cache().invalidate_prefix("hotspots:", settings=settings)

        for gid, risk in escalated_events:
            try:
                notify_grievance_event(
                    grievance_id=gid,
                    officer_event="SLA_REMINDER",
                    admin_event="ADMIN_CRITICAL_ESCALATION" if risk == "OVERDUE" else None,
                    event_version=f"sla:{risk}",
                    session_factory=session_factory,
                    settings=settings,
                )
            except Exception as exc:
                logger.warning("SLA escalation email hook skipped: %s", exc)

        logger.info(
            "SLA monitor tick: checked=%d updated=%d overdue=%d", checked, updated, overdue
        )

    except Exception as exc:
        logger.error("SLA monitor tick failed: %s", exc)
        overdue = -1  # signal error state to health endpoint

    with _STATUS_LOCK:
        _monitor_status["last_run"] = now.isoformat()
        _monitor_status["last_checked"] = checked
        _monitor_status["last_updated"] = updated
        _monitor_status["overdue_count"] = overdue


# ---------------------------------------------------------------------------
# Scheduler lifecycle
# ---------------------------------------------------------------------------


def start_sla_monitor(
    session_factory: sessionmaker[Session],
    settings: Settings | None = None,
    *,
    interval_minutes: int = 15,
) -> Any:
    """Start APScheduler background job. Returns the scheduler (call .shutdown() to stop)."""
    cfg = settings or get_settings()
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        logger.warning(
            "apscheduler not installed — SLA monitor disabled. "
            "Add apscheduler>=3.10.0 to requirements.txt."
        )
        return None

    scheduler = BackgroundScheduler(daemon=True)
    scheduler.add_job(
        _run_sla_monitor_tick,
        trigger="interval",
        minutes=interval_minutes,
        next_run_time=datetime.now(UTC),
        args=[session_factory, cfg],
        id="sla_monitor",
        name="SLA Risk Monitor",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    with _STATUS_LOCK:
        _monitor_status["running"] = True
    logger.info("SLA monitor started (interval=%d min).", interval_minutes)
    return scheduler


def stop_sla_monitor(scheduler: Any) -> None:
    """Gracefully stop the APScheduler background job."""
    if scheduler is None:
        return
    try:
        scheduler.shutdown(wait=False)
    except Exception as exc:
        logger.warning("SLA monitor shutdown warning: %s", exc)
    with _STATUS_LOCK:
        _monitor_status["running"] = False
    logger.info("SLA monitor stopped.")
