"""Generic JWT / JWKS authentication with controlled local demo-role fallback."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import Header, HTTPException
from jwt import PyJWKClient

from backend.app.config import Settings, get_settings

DEMO_ONLY_ROLES = {"citizen", "officer", "officer_basic", "admin"}


@dataclass(frozen=True)
class ActorContext:
    """Resolved request identity, role, and optional JWT metadata."""

    user_id: str
    role: str
    auth_mode: str
    department_id: str | None = None
    jti: str | None = None
    token_exp: int | None = None


@lru_cache(maxsize=4)
def _get_jwks_client(jwks_url: str) -> PyJWKClient:
    return PyJWKClient(jwks_url, cache_keys=True)


def _decode_jwt_claims(token: str, cfg: Settings) -> dict[str, object]:
    jwks_url = cfg.jwt_jwks_url.strip()
    secret = cfg.resolved_jwt_secret
    verify_opts: dict[str, object] = {"verify_aud": bool(cfg.jwt_audience.strip())}
    decode_kwargs: dict[str, object] = {"options": verify_opts}
    if cfg.jwt_audience.strip():
        decode_kwargs["audience"] = cfg.jwt_audience.strip()
    if cfg.jwt_issuer.strip():
        decode_kwargs["issuer"] = cfg.jwt_issuer.strip()

    if jwks_url:
        try:
            signing_key = _get_jwks_client(jwks_url).get_signing_key_from_jwt(token)
            return dict(
                jwt.decode(
                    token,
                    signing_key.key,
                    algorithms=["RS256", "ES256", "EdDSA"],
                    **decode_kwargs,  # type: ignore[arg-type]
                )
            )
        except jwt.PyJWTError as exc:
            raise HTTPException(status_code=401, detail=f"Invalid JWT token: {exc}") from exc

    if not secret:
        raise HTTPException(
            status_code=401,
            detail="Bearer token provided but JWT_SECRET / JWT_JWKS_URL is not configured.",
        )
    try:
        return dict(
            jwt.decode(
                token,
                secret,
                algorithms=["HS256"],
                **decode_kwargs,  # type: ignore[arg-type]
            )
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail=f"Invalid JWT token: {exc}") from exc


def resolve_actor_context(
    *,
    authorization: str | None = None,
    x_demo_role: str = "citizen",
    x_demo_actor: str = "demo-user",
    settings: Settings | None = None,
) -> ActorContext:
    """Resolve authenticated identity from JWT / JWKS or controlled demo headers."""
    cfg = settings or get_settings()

    if authorization and authorization.strip().lower().startswith("bearer "):
        token = authorization.strip()[7:].strip()
        claims = _decode_jwt_claims(token, cfg)
        app_meta = claims.get("app_metadata") or {}
        raw_role = (
            claims.get("user_role")
            or (app_meta.get("role") if isinstance(app_meta, dict) else None)
            or claims.get("role")
            or "citizen"
        )
        sub = str(claims.get("sub") or x_demo_actor or "jwt-user")
        dept_id = str(claims["department_id"]) if claims.get("department_id") else None
        jti = str(claims["jti"]) if claims.get("jti") else None
        token_exp = int(claims["exp"]) if claims.get("exp") is not None else None
        if jti:
            from backend.app.db.models import RevokedToken
            from backend.app.db.session import get_session_factory, system_rls_context

            try:
                factory = get_session_factory(cfg)
                with factory() as session, system_rls_context(session):
                    if session.get(RevokedToken, jti) is not None:
                        raise HTTPException(
                            status_code=401,
                            detail="Token has been revoked. Please sign in again.",
                        )
            except HTTPException:
                raise
            except Exception as exc:
                import logging

                logging.getLogger(__name__).warning("Revocation lookup skipped: %s", exc)
        return ActorContext(
            user_id=sub,
            role=str(raw_role).strip().lower(),
            auth_mode="jwt",
            department_id=dept_id,
            jti=jti,
            token_exp=token_exp,
        )

    if not cfg.demo_auth_enabled:
        raise HTTPException(
            status_code=401,
            detail="Authentication required (DEMO_AUTH_ENABLED=false; provide Bearer JWT).",
        )

    # Never allow header spoofing of privileged internal markers like citizen_owner / owner
    requested_role = (x_demo_role.strip().lower() or "citizen")
    normalized_role = requested_role if requested_role in DEMO_ONLY_ROLES else "citizen"
    return ActorContext(
        user_id=x_demo_actor.strip() or "demo-user",
        role=normalized_role,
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


def can_view_sensitive(
    actor: ActorContext,
    *,
    citizen_id: str | None = None,
    allow_basic: bool = False,
) -> bool:
    """Return True only for authorised officers/admins or JWT-verified grievance owners."""
    role = actor.role.strip().lower()
    if role in {"officer", "admin"}:
        return True
    if allow_basic and role == "officer_basic":
        return True
    if (
        actor.auth_mode == "jwt"
        and citizen_id
        and actor.user_id == citizen_id
    ):
        return True
    return False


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


def require_admin(actor: ActorContext, *, detail: str | None = None) -> str:
    """Enforce administrator-only authorization."""
    return require_roles(
        actor,
        "admin",
        detail=detail or "Administrator role is required to perform this action.",
    )
