"""Dataset validation, uniqueness, join integrity, and Phase 1 catalog API tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.config import Settings
from backend.app.db.models import CategoryMaster, DepartmentDirectory, GrievanceHistory
from backend.app.db.session import get_session_factory, init_db
from backend.app.main import create_app
from scripts.seed_datasets import seed_database, validate_datasets


def test_required_columns_unique_ids_and_valid_joins() -> None:
    report = validate_datasets()
    assert report["counts"] == {"departments": 20, "categories": 30, "history": 800}
    assert report["joins_valid"] is True


def test_seed_database_preserves_ids_and_policy_flags(tmp_path: Path) -> None:
    db_path = tmp_path / "test_seed.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path.as_posix()}",
        local_data_dir=str(tmp_path),
    )
    init_db(settings)
    factory = get_session_factory(settings)
    with factory() as session:
        counts = seed_database(session, settings=settings)
        assert counts == {"departments": 20, "categories": 30, "history": 800, "embeddings": 800}

        cats = session.scalars(select(CategoryMaster)).all()
        sensitive_ids = sorted(c.category_id for c in cats if c.sensitive)
        id_hiding_ids = sorted(c.category_id for c in cats if c.identity_hiding)
        assert sensitive_ids == ["C010", "C017", "C018", "C026", "C030"]
        assert id_hiding_ids == ["C010", "C017", "C018", "C026", "C030"]
        for cat in cats:
            if cat.sensitive:
                assert cat.auto_resolution_allowed is False

        dept_ids = {d.department_id for d in session.scalars(select(DepartmentDirectory)).all()}
        assert "D001" in dept_ids and "D020" in dept_ids

        hist = session.get(GrievanceHistory, "GRV-00036")
        assert hist is not None
        assert hist.broad_location_locality == "Pathrad"


def test_phase1_health_and_catalog_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "api_p1.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    from backend.app.config import get_settings

    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        payload = health.json()
        assert payload["status"] == "ok"
        # New detailed health response: seeded_counts live under checks.db
        db_check = payload.get("checks", {}).get("db", {})
        seeded = db_check.get("seeded_counts", payload.get("seeded_counts", {}))
        assert seeded.get("categories") == 30
        assert seeded.get("departments") == 20
        assert seeded.get("history_records", seeded.get("history")) == 800

        cats = client.get("/api/categories")
        assert cats.status_code == 200
        assert len(cats.json()) == 30

        depts = client.get("/api/departments")
        assert depts.status_code == 200
        assert len(depts.json()) == 20

        hist = client.get("/api/grievances/history", params={"q": "Jamb", "limit": 10})
        assert hist.status_code == 200
        items = hist.json()
        assert len(items) > 0
        # Sensitive history must be masked in public search
        for item in items:
            if item["sensitive"] or item["identity_hiding"]:
                assert item["complaint_text"].startswith("[REDACTED SENSITIVE RECORD]")
    get_settings.cache_clear()
