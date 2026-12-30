"""Email notification preferences, delivery log, status, and retry routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import (
    ActorContext,
    get_actor_context,
    get_actor_db,
    require_admin,
)
from backend.app.config import get_settings
from backend.app.db.models import EmailNotification, NotificationPreference
from backend.app.services.email_notifications import (
    get_or_create_preferences,
    retry_notification_by_id,
)

router = APIRouter(prefix="/api/email-notifications", tags=["email-notifications"])


class NotificationPreferencesUpdate(BaseModel):
    email_enabled: bool | None = None
    status_updates: bool | None = None
    sla_and_escalations: bool | None = None
    language: str | None = Field(default=None, max_length=16)


def _serialize_pref(pref: NotificationPreference) -> dict[str, Any]:
    return {
        "user_id": pref.user_id,
        "email_enabled": pref.email_enabled,
        "status_updates": pref.status_updates,
        "sla_and_escalations": pref.sla_and_escalations,
        "language": pref.language,
        "updated_at": pref.updated_at,
    }


def _serialize_notif(row: EmailNotification, *, mask_sensitive: bool = False) -> dict[str, Any]:
    return {
        "id": row.id,
        "recipient_email": "[REDACTED]" if mask_sensitive else row.recipient_email,
        "recipient_role": row.recipient_role,
        "event_type": row.event_type,
        "grievance_id": row.grievance_id,
        "language": row.language,
        "subject": "Confidential notification" if mask_sensitive else row.subject,
        "is_sensitive": row.is_sensitive,
        "provider": row.provider,
        "delivery_status": row.delivery_status,
        "attempt_count": row.attempt_count,
        "last_error": row.last_error,
        "created_at": row.created_at,
        "last_attempted_at": row.last_attempted_at,
        "sent_at": row.sent_at,
    }


@router.get("/status")
def get_email_provider_status(
    actor: ActorContext = Depends(get_actor_context),
) -> dict[str, Any]:
    """Return safe email provider configuration status (never exposes passwords/keys)."""
    require_admin(actor)
    cfg = get_settings()
    return {
        "provider": cfg.active_email_mode,
        "configured": cfg.active_email_mode != "disabled",
        "email_from": cfg.email_from,
        "email_from_name": cfg.email_from_name,
        "max_retries": cfg.email_max_retries,
        "rate_limit_per_minute": cfg.email_rate_limit_per_minute,
    }


@router.get("/preferences")
def get_my_preferences(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    """Return authenticated user's notification preferences."""
    pref = get_or_create_preferences(db, actor.user_id)
    return _serialize_pref(pref)


@router.put("/preferences")
def update_my_preferences(
    payload: NotificationPreferencesUpdate,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    """Update authenticated user's email notification preferences."""
    pref = get_or_create_preferences(db, actor.user_id)
    if payload.email_enabled is not None:
        pref.email_enabled = payload.email_enabled
    if payload.status_updates is not None:
        pref.status_updates = payload.status_updates
    if payload.sla_and_escalations is not None:
        pref.sla_and_escalations = payload.sla_and_escalations
    if payload.language is not None:
        lang = payload.language.strip().lower()[:2]
        if lang not in {"en", "hi", "mr"}:
            raise HTTPException(status_code=400, detail="language must be en, hi, or mr.")
        pref.language = lang
    db.commit()
    db.refresh(pref)
    return _serialize_pref(pref)


@router.get("")
def list_email_notifications(
    grievance_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[dict[str, Any]]:
    """List email delivery records scoped strictly by caller role & sensitive rules."""
    stmt = select(EmailNotification)
    if actor.role == "citizen":
        stmt = stmt.where(EmailNotification.recipient_user_id == actor.user_id)
    elif actor.role == "officer_basic":
        stmt = stmt.where(EmailNotification.is_sensitive.is_(False))
    if grievance_id:
        stmt = stmt.where(EmailNotification.grievance_id == grievance_id)
    rows = db.scalars(stmt.order_by(EmailNotification.created_at.desc()).limit(limit)).all()
    mask_basic = actor.role == "officer_basic"
    return [
        _serialize_notif(r, mask_sensitive=(mask_basic and r.is_sensitive))
        for r in rows
    ]


@router.post("/{notif_id}/retry")
def retry_email_notification(
    notif_id: str,
    actor: ActorContext = Depends(get_actor_context),
) -> dict[str, Any]:
    """Retry a failed email notification (admin-only)."""
    require_admin(actor)
    try:
        return retry_notification_by_id(notif_id, settings=get_settings())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
