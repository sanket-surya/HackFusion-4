"""Domain exception hierarchy mapped consistently to HTTP status codes."""

from __future__ import annotations


class DomainError(Exception):
    """Base class for expected domain errors."""

    status_code: int = 400

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code


class NotFoundError(DomainError, LookupError):
    """Raised when a requested resource does not exist (HTTP 404)."""

    status_code: int = 404


class ConflictError(DomainError, ValueError):
    """Raised on lifecycle or uniqueness conflicts (HTTP 409)."""

    status_code: int = 409


class AuthorizationError(DomainError, PermissionError):
    """Raised when the caller lacks required role or ownership (HTTP 403)."""

    status_code: int = 403
