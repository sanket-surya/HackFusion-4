"""Canonical settings re-export for clean core layering."""

from backend.app.config import PROJECT_ROOT, Settings, get_settings, normalize_postgres_url

__all__ = ["PROJECT_ROOT", "Settings", "get_settings", "normalize_postgres_url"]
