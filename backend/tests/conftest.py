"""Shared pytest isolation defaults (never alters production .env)."""

from __future__ import annotations

import pytest

from backend.app.config import get_settings


@pytest.fixture(autouse=True)
def _default_test_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep legacy demo-header tests isolated when local .env runs with DEMO_AUTH_ENABLED=false."""
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()
