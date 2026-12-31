"""Authentication, login, logout (token revocation), and admin user-management routes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import (
    ActorContext,
    get_actor_context,
    get_actor_db,
    get_db,
    require_admin,
)
from backend.app.core.config import get_settings
from backend.app.db.models import UserAccount
from backend.app.services.auth_service import (
    authenticate_user,
    create_access_token,
    create_user_account,
    revoke_token,
    serialize_user,
    update_user_account,
)
from backend.app.services.email_notifications import notify_user_registered

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    full_name: str = Field(..., min_length=2, max_length=200)
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)


class AdminCreateUserRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    full_name: str = Field(..., min_length=2, max_length=200)
    password: str = Field(..., min_length=8, max_length=128)
    role: str = Field(default="officer")
    department_id: str | None = None


class AdminUpdateUserRequest(BaseModel):
    role: str | None = None
    department_id: str | None = None
    is_active: bool | None = None


@router.post("/register", status_code=201)
def register_citizen(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Self-register a citizen account (always role='citizen')."""
    user = create_user_account(
        db,
        email=payload.email,
        full_name=payload.full_name,
        password=payload.password,
        role="citizen",
    )
    settings = get_settings()
    try:
        notify_user_registered(
            user.user_id,
            user.email,
            user.full_name,
            settings=settings,
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Registration email hook skipped: %s", exc)
    token_data: dict[str, Any] = {}
    if settings.resolved_jwt_secret:
        token, expires_in, _ = create_access_token(user, settings=settings)
        token_data = {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": expires_in,
        }
    return {**token_data, "user": serialize_user(user)}


@router.post("/login")
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Authenticate email/password and issue a signed JWT access token."""
    user = authenticate_user(db, email=payload.email, password=payload.password)
    token, expires_in, _ = create_access_token(user, settings=get_settings())
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": serialize_user(user),
    }


@router.post("/logout")
def logout(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    """Invalidate the caller's active Bearer JWT by recording its JTI."""
    if actor.auth_mode != "jwt" or not actor.jti:
        return {"status": "ok", "message": "Signed out (no revocable JWT presented)."}
    exp_dt = (
        datetime.fromtimestamp(actor.token_exp, tz=UTC)
        if actor.token_exp
        else datetime.now(UTC)
    )
    revoke_token(db, jti=actor.jti, user_id=actor.user_id, expires_at=exp_dt)
    return {"status": "ok", "message": "Token revoked and signed out."}


@router.get("/me")
def get_me(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    """Return authenticated caller identity and profile."""
    user = db.get(UserAccount, actor.user_id)
    if user is not None:
        return {"auth_mode": actor.auth_mode, "user": serialize_user(user)}
    if actor.auth_mode == "jwt":
        return {
            "auth_mode": actor.auth_mode,
            "user": {
                "user_id": actor.user_id,
                "role": actor.role,
                "department_id": actor.department_id,
            },
        }
    return {
        "auth_mode": actor.auth_mode,
        "user": {
            "user_id": actor.user_id,
            "role": actor.role,
            "department_id": actor.department_id,
            "is_demo_header": True,
        },
    }


@router.get("/users")
def list_users(
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> list[dict[str, Any]]:
    """List all user accounts (admin-only; never exposes password hashes)."""
    require_admin(actor)
    rows = db.scalars(select(UserAccount).order_by(UserAccount.created_at.desc())).all()
    return [serialize_user(r) for r in rows]


@router.post("/officers", status_code=201)
def create_officer(
    payload: AdminCreateUserRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    """Provision an officer, basic officer, or admin account (admin-only)."""
    require_admin(actor)
    user = create_user_account(
        db,
        email=payload.email,
        full_name=payload.full_name,
        password=payload.password,
        role=payload.role,
        department_id=payload.department_id,
    )
    return {"user": serialize_user(user)}


@router.patch("/users/{user_id}")
def patch_user(
    user_id: str,
    payload: AdminUpdateUserRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> dict[str, Any]:
    """Update a user's role, department scope, or active status (admin-only)."""
    require_admin(actor)
    if user_id == actor.user_id and payload.is_active is False:
        raise HTTPException(status_code=400, detail="Admins cannot deactivate their own account.")
    user = update_user_account(
        db,
        user_id=user_id,
        role=payload.role,
        department_id=payload.department_id,
        is_active=payload.is_active,
    )
    return {"user": serialize_user(user)}
