"""Supabase JWT authentication with controlled local demo-role fallback."""

from __future__ import annotations

from dataclasses import dataclass

import jwt
from fastapi import Header, HTTPException

from backend.app.config import Settings, get_settings


@dataclass(frozen=True)
class ActorContext:
    """Resolved request identity and role."""

    user_id: str
    role: str
    auth_mode: str


def resolve_actor_context(
    *,
    authorization: str | None = None,
    x_demo_role: str = "citizen",
    x_demo_actor: str = "demo-user",
    settings: Settings | None = None,
) -> ActorContext:
    """Resolve authenticated identity from Supabase JWT or controlled demo headers."""
    cfg = settings or get_settings()

    if authorization and authorization.strip().lower().startswith("bearer "):
        token = authorization.strip()[7:].strip()
        secret = cfg.supabase_jwt_secret.strip()
        if not secret:
            raise HTTPException(
                status_code=401,
                detail="Bearer token provided but SUPABASE_JWT_SECRET is not configured.",
            )
        try:
            claims = jwt.decode(
                token,
                secret,
                algorithms=["HS256"],
                options={"verify_aud": False},
            )
        except jwt.PyJWTError as exc:
            raise HTTPException(status_code=401, detail=f"Invalid JWT token: {exc}") from exc

        app_meta = claims.get("app_metadata") or {}
        raw_role = (
            claims.get("user_role")
            or (app_meta.get("role") if isinstance(app_meta, dict) else None)
            or claims.get("role")
            or "citizen"
        )
        sub = str(claims.get("sub") or x_demo_actor or "jwt-user")
        return ActorContext(
            user_id=sub,
            role=str(raw_role).strip().lower(),
            auth_mode="supabase_jwt",
        )

    if not cfg.demo_auth_enabled:
        raise HTTPException(
            status_code=401,
            detail="Authentication required (DEMO_AUTH_ENABLED=false; provide Bearer JWT).",
        )

    return ActorContext(
        user_id=x_demo_actor.strip() or "demo-user",
        role=x_demo_role.strip().lower() or "citizen",
        auth_mode="demo_header",
    )


def get_actor_context(
    authorization: str | None = Header(default=None),
    x_demo_role: str = Header(default="citizen"),
    x_demo_actor: str = Header(default="demo-user"),
) -> ActorContext:
    """FastAPI dependency returning verified ActorContext."""
    return resolve_actor_context(
        authorization=authorization,
        x_demo_role=x_demo_role,
        x_demo_actor=x_demo_actor,
    )


def require_roles(actor: ActorContext, *allowed_roles: str, detail: str | None = None) -> str:
    """Validate that the resolved actor holds one of the allowed normalized roles."""
    norm = actor.role.strip().lower()
    allowed = {r.strip().lower() for r in allowed_roles}
    if norm not in allowed:
        raise HTTPException(
            status_code=403,
            detail=detail or "You do not have permission to perform this action.",
        )
    return norm


def require_officer(
    actor: ActorContext, *, allow_basic: bool = False, detail: str | None = None
) -> str:
    """Enforce officer/admin authorization consistently across all protected endpoints."""
    roles = ["officer", "admin"]
    if allow_basic:
        roles.append("officer_basic")
    return require_roles(
        actor,
        *roles,
        detail=detail
        or "Authorised officer role (X-Demo-Role: officer or valid Bearer JWT) is required.",
    )
