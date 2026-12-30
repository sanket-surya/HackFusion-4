"""Reusable FastAPI dependencies for authentication, RBAC, and DB sessions."""

from backend.app.api.dependencies.auth import (
    ActorContext,
    get_actor_context,
    get_actor_db,
    get_db,
    require_admin,
    require_officer,
)

__all__ = [
    "ActorContext",
    "get_actor_context",
    "get_actor_db",
    "get_db",
    "require_admin",
    "require_officer",
]
