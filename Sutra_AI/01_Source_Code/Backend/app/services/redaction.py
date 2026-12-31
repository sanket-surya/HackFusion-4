"""Safe text redaction helpers for sensitive and identity-hiding grievances."""

from __future__ import annotations

REDACTED_TEXT = "[PROTECTED SENSITIVE GRIEVANCE — CONTENT RESTRICTED TO AUTHORISED OFFICERS]"
REDACTED_LOCATION = "[PROTECTED LOCATION]"


def redact_grievance_text(
    text: str, *, sensitive: bool, identity_hiding: bool, viewer_role: str
) -> tuple[str, bool]:
    """Mask sensitive complaint text unless viewer is an authorised officer or admin."""
    role = viewer_role.strip().lower()
    if (sensitive or identity_hiding) and role not in {"officer", "admin", "owner"}:
        return REDACTED_TEXT, True
    return text, False


def redact_location(
    location: str | None, *, sensitive: bool, identity_hiding: bool, viewer_role: str
) -> str | None:
    """Mask precise location from public views when sensitive/identity-hiding."""
    role = viewer_role.strip().lower()
    if (sensitive or identity_hiding) and role not in {"officer", "admin", "owner"}:
        return REDACTED_LOCATION
    return location
