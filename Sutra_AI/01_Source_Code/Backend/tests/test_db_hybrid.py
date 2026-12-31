"""Hybrid Neon/PostgreSQL + automatic local SQLite fallback tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config import get_settings
from backend.app.db.session import get_engine
from backend.app.main import create_app


def test_unreachable_postgres_falls_back_cleanly_to_local_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://neon_user:super_secret_pw@127.0.0.1:59999/neondb?sslmode=require",
    )
    monkeypatch.setenv("DB_FALLBACK_TO_SQLITE", "true")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    get_settings.cache_clear()

    app = create_app()
    try:
        with TestClient(app) as client:
            health = client.get("/api/health")
            assert health.status_code == 200
            body = health.json()
            db_check = body["checks"]["db"]
            assert db_check["configured_backend"] == "postgresql_pgvector"
            assert db_check["backend"] == "sqlite_local_fallback"
            assert db_check["fallback_active"] is True
            assert "super_secret_pw" not in str(db_check.get("fallback_reason") or "")
            assert db_check["seeded_counts"]["categories"] == 30
            assert db_check["seeded_counts"]["history_records"] == 800

            chat = client.post(
                "/api/chat",
                json={"message": "Water leak near market road", "language": "en"},
            )
            assert chat.status_code == 200
            assert chat.json()["suggested_action"]["to"] == "/complaints/new"
    finally:
        get_engine(get_settings()).dispose()
        get_settings.cache_clear()


def test_neon_url_normalization_and_unpooled_migration_pairing() -> None:
    from backend.app.config import Settings

    pooled = (
        "postgresql://user:pass@ep-cool-demo-pooler.us-east-1.aws.neon.tech"
        "/neondb?sslmode=require"
    )
    direct = (
        "postgresql://user:pass@ep-cool-demo.us-east-1.aws.neon.tech"
        "/neondb?sslmode=require"
    )
    cfg = Settings(database_url=pooled, database_url_unpooled=direct)
    assert cfg.resolved_database_url.startswith("postgresql+psycopg://")
    assert cfg.resolved_migration_database_url == (
        "postgresql+psycopg://user:pass@ep-cool-demo.us-east-1.aws.neon.tech"
        "/neondb?sslmode=require"
    )

    # Local/test override ignores mismatched unpooled host from .env
    override_cfg = Settings(
        database_url="postgresql://u:p@localhost:5432/testdb",
        database_url_unpooled=direct,
    )
    assert override_cfg.resolved_migration_database_url == (
        "postgresql+psycopg://u:p@localhost:5432/testdb"
    )


def test_unreachable_postgres_raises_when_fallback_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://neon_user:secret@127.0.0.1:59999/neondb?sslmode=require",
    )
    monkeypatch.setenv("DB_FALLBACK_TO_SQLITE", "false")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()

    try:
        with pytest.raises((SQLAlchemyError, OSError)):
            with TestClient(create_app()):
                pass
    finally:
        get_settings.cache_clear()
