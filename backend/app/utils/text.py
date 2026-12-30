"""Small stateless text normalization helpers."""

from __future__ import annotations


def clean_optional_str(value: str | None, *, max_length: int | None = None) -> str | None:
    """Trim whitespace and collapse blank strings to None."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if max_length is not None:
        return cleaned[:max_length]
    return cleaned
