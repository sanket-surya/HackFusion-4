"""Extensions 04 & 05: Evidence anti-spoofing verification, offline sync, and silent citizens."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import (
    Attachment,
    CitizenFollowup,
    EvidenceVerification,
    Grievance,
    OfflineSyncReceipt,
    ReviewQueueItem,
)
from backend.app.graph.workflow import resume_or_submit_grievance
from backend.app.schemas.grievance import GrievanceSubmitRequest
from backend.app.security.auth import ActorContext
from backend.app.services.audit import append_audit_event
from backend.app.services.email_notifications import notify_grievance_event


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 3)


def _hamming_hex(a: str | None, b: str | None) -> int | None:
    if not a or not b or len(a) != len(b):
        return None
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        return None


def verify_grievance_evidence(
    db: Session,
    *,
    grievance_id: str,
    actor: ActorContext,
) -> EvidenceVerification:
    """Inspect before/after attachments for reuse, perceptual duplication, GPS, and EXIF."""
    grv = db.get(Grievance, grievance_id)
    if grv is None:
        raise LookupError(f"Grievance '{grievance_id}' not found.")

    atts = list(
        db.scalars(
            select(Attachment)
            .where(Attachment.grievance_id == grievance_id)
            .order_by(Attachment.created_at.asc())
        ).all()
    )
    if not atts:
        raise ValueError("No evidence attachments uploaded for this grievance.")

    before_att = next((a for a in atts if a.evidence_role in {"before", "citizen"}), atts[0])
    after_att = next((a for a in atts if a.evidence_role == "after"), None)

    flags: list[str] = []
    sha_dup = False
    phash_dup = False
    exif_warn = False
    gps_km: float | None = None

    # Reused SHA-256 across any other attachment (same or different grievance)
    other_atts = list(
        db.scalars(select(Attachment).where(Attachment.id != before_att.id)).all()
    )
    for target in [x for x in (before_att, after_att) if x is not None]:
        if target.sha256_hash:
            match = [
                o for o in other_atts if o.id != target.id and o.sha256_hash == target.sha256_hash
            ]
            if match:
                sha_dup = True
                flags.append(f"SHA256_REUSED:{target.evidence_role}")
        if not target.exif_metadata and target.mime_type.startswith("image/"):
            exif_warn = True
            flags.append(f"MISSING_EXIF:{target.evidence_role}")

    if before_att and after_att:
        if before_att.sha256_hash and before_att.sha256_hash == after_att.sha256_hash:
            sha_dup = True
            flags.append("IDENTICAL_BEFORE_AFTER_FILE")
        dist = _hamming_hex(before_att.perceptual_hash, after_att.perceptual_hash)
        if dist is not None and dist <= 4:
            phash_dup = True
            flags.append(f"NEAR_IDENTICAL_PERCEPTUAL_HASH:d={dist}")
        if (
            before_att.gps_lat is not None
            and before_att.gps_lon is not None
            and after_att.gps_lat is not None
            and after_att.gps_lon is not None
        ):
            gps_km = _haversine_km(
                before_att.gps_lat, before_att.gps_lon, after_att.gps_lat, after_att.gps_lon
            )
            if gps_km > 0.5:
                flags.append(f"GPS_MISMATCH:{gps_km}km")
    else:
        flags.append("MISSING_AFTER_REPAIR_PHOTO")

    if sha_dup or phash_dup or (gps_km is not None and gps_km > 0.5):
        verdict = "SUSPICIOUS"
    elif exif_warn or not after_att:
        verdict = "NEEDS_HUMAN_REVIEW"
    else:
        verdict = "VERIFIED"

    ver = EvidenceVerification(
        id=f"EVR-{uuid4().hex[:10].upper()}",
        grievance_id=grievance_id,
        before_attachment_id=before_att.id if before_att else None,
        after_attachment_id=after_att.id if after_att else None,
        sha256_duplicate=sha_dup,
        perceptual_duplicate=phash_dup,
        gps_distance_km=gps_km,
        exif_warning=exif_warn,
        flags_json=sorted(set(flags)),
        verdict=verdict,
    )
    db.add(ver)

    if verdict == "SUSPICIOUS":
        grv.human_review_required = True
        existing_rq = db.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.grievance_id == grievance_id)
        ).first()
        if existing_rq is None:
            db.add(
                ReviewQueueItem(
                    id=f"REV-{uuid4().hex[:12].upper()}",
                    grievance_id=grievance_id,
                    reason=f"Suspicious evidence flagged ({', '.join(ver.flags_json)})",
                    priority="HIGH",
                    sensitive=grv.sensitive,
                    identity_hiding=grv.identity_hiding,
                    confidence=grv.confidence,
                    confidence_level=grv.confidence_level,
                    review_status="PENDING",
                )
            )
    append_audit_event(
        db,
        grievance=grv,
        grievance_id=grievance_id,
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action="EVIDENCE_VERIFIED",
        output_summary=(
            f"Evidence check verdict={verdict} flags={','.join(ver.flags_json) or 'none'}"
        ),
        tool_name="verify_evidence",
        tool_result=verdict,
    )
    db.commit()
    db.refresh(ver)
    return ver


def sync_offline_grievance(
    db: Session,
    *,
    client_request_id: str,
    payload: GrievanceSubmitRequest,
    actor: ActorContext,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Idempotently persist an offline-queued grievance preventing duplicates on retry."""
    key = client_request_id.strip()
    if not key:
        raise ValueError("client_request_id is required for idempotent offline sync.")
    existing = db.get(OfflineSyncReceipt, key)
    if existing is not None:
        return {
            "client_request_id": key,
            "grievance_id": existing.grievance_id,
            "duplicate": True,
            "synced_at": existing.synced_at,
        }

    cfg = settings or get_settings()
    if actor.role == "citizen":
        payload.citizen_id = actor.user_id
    state = resume_or_submit_grievance(db, payload, settings=cfg, actor=actor)
    gid = state["grievance_id"]
    receipt = OfflineSyncReceipt(
        client_request_id=key,
        grievance_id=gid,
        citizen_id=actor.user_id,
    )
    db.add(receipt)
    db.commit()
    db.refresh(receipt)
    return {
        "client_request_id": key,
        "grievance_id": gid,
        "duplicate": False,
        "synced_at": receipt.synced_at,
    }


def create_citizen_followup(
    db: Session,
    *,
    grievance_id: str,
    timeout_hours: int = 72,
) -> CitizenFollowup:
    grv = db.get(Grievance, grievance_id)
    if grv is None:
        raise LookupError(f"Grievance '{grievance_id}' not found.")
    existing = db.scalars(
        select(CitizenFollowup).where(
            CitizenFollowup.grievance_id == grievance_id,
            CitizenFollowup.status == "AWAITING_RESPONSE",
        )
    ).first()
    if existing is not None:
        return existing
    fu = CitizenFollowup(
        id=f"CFU-{uuid4().hex[:10].upper()}",
        grievance_id=grievance_id,
        citizen_id=grv.citizen_id,
        status="AWAITING_RESPONSE",
        timeout_at=datetime.now(UTC) + timedelta(hours=max(timeout_hours, 1)),
    )
    db.add(fu)
    db.commit()
    db.refresh(fu)
    return fu


def record_citizen_response(
    db: Session,
    *,
    grievance_id: str,
    response_text: str,
    actor: ActorContext,
) -> CitizenFollowup:
    grv = db.get(Grievance, grievance_id)
    if grv is None:
        raise LookupError(f"Grievance '{grievance_id}' not found.")
    if actor.role == "citizen" and grv.citizen_id != actor.user_id:
        raise PermissionError("Only the owning citizen may respond to this follow-up.")
    fu = db.scalars(
        select(CitizenFollowup).where(
            CitizenFollowup.grievance_id == grievance_id,
            CitizenFollowup.status == "AWAITING_RESPONSE",
        )
    ).first()
    if fu is None:
        fu = CitizenFollowup(
            id=f"CFU-{uuid4().hex[:10].upper()}",
            grievance_id=grievance_id,
            citizen_id=grv.citizen_id,
            status="RESPONDED",
            timeout_at=datetime.now(UTC),
        )
        db.add(fu)
    fu.status = "RESPONDED"
    fu.response_text = response_text.strip()[:2000]
    fu.responded_at = datetime.now(UTC)
    grv.status = "IN_PROGRESS"
    append_audit_event(
        db,
        grievance=grv,
        grievance_id=grievance_id,
        actor_type="CITIZEN",
        actor_name=actor.user_id,
        action="CITIZEN_FOLLOWUP_RESPONDED",
        output_summary="Citizen supplied requested follow-up response.",
    )
    db.commit()
    db.refresh(fu)
    return fu


def sweep_silent_citizens(
    db: Session,
    *,
    actor: ActorContext,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Escalate unanswered citizen follow-ups past timeout; never silently discard a grievance."""
    now = datetime.now(UTC)
    awaiting = list(
        db.scalars(
            select(CitizenFollowup).where(CitizenFollowup.status == "AWAITING_RESPONSE")
        ).all()
    )
    reminded: list[str] = []
    escalated: list[str] = []
    for fu in awaiting:
        t_at = fu.timeout_at if fu.timeout_at.tzinfo else fu.timeout_at.replace(tzinfo=UTC)
        if t_at <= now:
            fu.status = "ESCALATED_SILENT"
            fu.reminder_count += 1
            fu.last_reminded_at = now
            grv = db.get(Grievance, fu.grievance_id)
            if grv is not None:
                grv.human_review_required = True
                grv.status = "HUMAN_INTERVENTION_REQUIRED"
                append_audit_event(
                    db,
                    grievance=grv,
                    grievance_id=grv.grievance_id,
                    actor_type="AI_SYSTEM_DEMO",
                    actor_name=actor.user_id,
                    action="SILENT_CITIZEN_ESCALATED",
                    output_summary=(
                        "Citizen response timeout reached; grievance preserved and "
                        "escalated for human officer intervention."
                    ),
                )
            escalated.append(fu.grievance_id)
        elif fu.reminder_count < 2:
            fu.reminder_count += 1
            fu.last_reminded_at = now
            reminded.append(fu.grievance_id)
    db.commit()

    cfg = settings or get_settings()
    for gid in escalated:
        notify_grievance_event(
            grievance_id=gid,
            citizen_event="INFO_REQUESTED",
            officer_event="REVIEW_REQUESTED",
            event_version="silent_escalated",
            settings=cfg,
        )
    return {
        "checked": len(awaiting),
        "reminded_count": len(reminded),
        "escalated_count": len(escalated),
        "reminded": reminded,
        "escalated": escalated,
    }
