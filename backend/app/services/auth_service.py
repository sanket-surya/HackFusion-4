"""Authentication, password hashing (scrypt), JWT issuing, and revocation service."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    DomainError,
    NotFoundError,
)
from backend.app.db.models import DepartmentDirectory, RevokedToken, UserAccount

ALLOWED_ROLES = frozenset({"citizen", "officer", "officer_basic", "admin"})
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def hash_password(password: str) -> str:
    """Hash password with per-user random salt using stdlib scrypt."""
    if not password or len(password) < 8:
        raise DomainError("Password must be at least 8 characters long.")
    salt = os.urandom(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    hash_b64 = base64.b64encode(digest).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${hash_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify password against stored scrypt hash using constant-time comparison."""
    try:
        scheme, n_s, r_s, p_s, salt_b64, expected_b64 = stored_hash.split("$", 5)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(expected_b64.encode("ascii"))
        computed = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(computed, expected)
    except Exception:
        return False


def create_access_token(
    user: UserAccount,
    *,
    settings: Settings | None = None,
) -> tuple[str, int, str]:
    """Issue a signed HS256 JWT access token returning (token, expires_in_sec, jti)."""
    cfg = settings or get_settings()
    secret = cfg.resolved_jwt_secret
    if not secret:
        raise DomainError(
            "JWT_SECRET is not configured. Set JWT_SECRET in your environment "
            "before issuing tokens.",
            status_code=503,
        )
    now = datetime.now(UTC)
    expires_in = int(cfg.access_token_expire_minutes) * 60
    exp = now + timedelta(seconds=expires_in)
    jti = f"jti-{uuid4().hex}"
    claims: dict[str, Any] = {
        "sub": user.user_id,
        "email": user.email,
        "user_role": user.role,
        "role": user.role,
        "department_id": user.department_id,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    if cfg.jwt_issuer.strip():
        claims["iss"] = cfg.jwt_issuer.strip()
    if cfg.jwt_audience.strip():
        claims["aud"] = cfg.jwt_audience.strip()
    token = jwt.encode(claims, secret, algorithm="HS256")
    return token, expires_in, jti


def is_token_revoked(db: Session, jti: str | None) -> bool:
    """Return True if a token JTI has been invalidated by logout."""
    if not jti:
        return False
    return db.get(RevokedToken, jti) is not None


def revoke_token(
    db: Session,
    *,
    jti: str,
    user_id: str,
    expires_at: datetime,
) -> None:
    """Persist a revoked JWT JTI so logout immediately invalidates it."""
    if db.get(RevokedToken, jti) is not None:
        return
    db.add(RevokedToken(jti=jti, user_id=user_id, expires_at=expires_at))
    db.commit()


def serialize_user(user: UserAccount) -> dict[str, Any]:
    """Safe public representation of a user account (never exposes password_hash)."""
    return {
        "user_id": user.user_id,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "department_id": user.department_id,
        "is_active": user.is_active,
        "last_login_at": user.last_login_at,
        "created_at": user.created_at,
    }


def _normalize_email(email: str) -> str:
    clean = email.strip().lower()
    if "@" not in clean or "." not in clean.split("@", 1)[-1]:
        raise DomainError("Provide a valid email address.")
    return clean


def create_user_account(
    db: Session,
    *,
    email: str,
    full_name: str,
    password: str,
    role: str = "citizen",
    department_id: str | None = None,
) -> UserAccount:
    """Create a new user account with validated role and optional department FK."""
    norm_email = _normalize_email(email)
    norm_role = role.strip().lower()
    if norm_role not in ALLOWED_ROLES:
        raise DomainError(f"Unsupported role '{role}'. Allowed: {sorted(ALLOWED_ROLES)}.")

    existing = db.scalars(select(UserAccount).where(UserAccount.email == norm_email)).first()
    if existing is not None:
        raise ConflictError(f"Account with email '{norm_email}' already exists.")

    dept_val: str | None = None
    if department_id:
        dept = db.get(DepartmentDirectory, department_id.strip())
        if dept is None or not dept.is_active:
            raise DomainError(f"Department '{department_id}' does not exist or is inactive.")
        dept_val = dept.department_id

    user = UserAccount(
        user_id=f"USR-{uuid4().hex[:12].upper()}",
        email=norm_email,
        full_name=full_name.strip()[:200],
        password_hash=hash_password(password),
        role=norm_role,
        department_id=dept_val,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def authenticate_user(db: Session, *, email: str, password: str) -> UserAccount:
    """Authenticate email + password against DB; reject inactive accounts."""
    norm_email = email.strip().lower()
    user = db.scalars(select(UserAccount).where(UserAccount.email == norm_email)).first()
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        raise AuthorizationError("Invalid email or password.", status_code=401)
    user.last_login_at = datetime.now(UTC)
    db.commit()
    db.refresh(user)
    return user


def update_user_account(
    db: Session,
    *,
    user_id: str,
    role: str | None = None,
    department_id: str | None = None,
    is_active: bool | None = None,
) -> UserAccount:
    """Admin-controlled update of user role, department scope, or active status."""
    user = db.get(UserAccount, user_id)
    if user is None:
        raise NotFoundError(f"User '{user_id}' not found.")
    if role is not None:
        norm_role = role.strip().lower()
        if norm_role not in ALLOWED_ROLES:
            raise DomainError(f"Unsupported role '{role}'.")
        user.role = norm_role
    if department_id is not None:
        if department_id.strip() == "":
            user.department_id = None
        else:
            dept = db.get(DepartmentDirectory, department_id.strip())
            if dept is None or not dept.is_active:
                raise DomainError(f"Department '{department_id}' does not exist or is inactive.")
            user.department_id = dept.department_id
    if is_active is not None:
        user.is_active = bool(is_active)
    db.commit()
    db.refresh(user)
    return user
