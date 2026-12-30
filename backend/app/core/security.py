"""Canonical security facade re-exporting auth, RBAC, and prompt-injection guards."""

from backend.app.security.auth import (
    DEMO_ONLY_ROLES,
    ActorContext,
    can_view_sensitive,
    get_actor_context,
    require_admin,
    require_officer,
    resolve_actor_context,
)
from backend.app.security.prompt_guard import inspect_for_prompt_injection

__all__ = [
    "DEMO_ONLY_ROLES",
    "ActorContext",
    "can_view_sensitive",
    "get_actor_context",
    "inspect_for_prompt_injection",
    "require_admin",
    "require_officer",
    "resolve_actor_context",
]
