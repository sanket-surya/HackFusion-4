"""Phase 3 tests for hybrid RAG, duplicate scoring without silent merge, and SLA calculation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.db.models import Grievance, GrievanceDuplicate
from backend.app.db.session import get_session_factory
from backend.app.main import create_app
from backend.app.services.duplicates import classify_duplicate_score
from backend.app.services.sla import calculate_sla_status


def test_sla_calculation_thresholds() -> None:
    now = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
    due_on, rem_on, risk_on = calculate_sla_status(
        submission_date=now, sla_days=5, reference_now=now
    )
    assert due_on == now + timedelta(days=5)
    assert rem_on == 5.0
    assert risk_on == "ON_TRACK"

    _, rem_risk, risk_at = calculate_sla_status(
        submission_date=now, sla_days=2, reference_now=now
    )
    assert rem_risk == 2.0
    assert risk_at == "AT_RISK"

    _, rem_over, risk_over = calculate_sla_status(
        submission_date=now - timedelta(days=4), sla_days=2, reference_now=now
    )
    assert rem_over < 0
    assert risk_over == "OVERDUE"


def test_duplicate_score_thresholds() -> None:
    assert classify_duplicate_score(0.85) == "PROBABLE_DUPLICATE"
    assert classify_duplicate_score(0.92) == "PROBABLE_DUPLICATE"
    assert classify_duplicate_score(0.65) == "POSSIBLE_RELATED"
    assert classify_duplicate_score(0.84) == "POSSIBLE_RELATED"
    assert classify_duplicate_score(0.64) == "NONE"


def test_phase3_rag_evidence_and_duplicate_preservation_without_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p3_intel.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        # Scenario A retrieves historical Pathrad pothole GRV-00036
        g1 = client.post(
            "/api/grievances",
            json={
                "original_text": (
                    "There is a pothole near Pathrad. Two-wheelers are having difficulty passing."
                ),
                "citizen_confirmed": True,
            },
        ).json()
        assert any(c["grievance_id"] == "GRV-00036" for c in g1["retrieved_cases"])
        assert all(
            c["evidence_notice"] == "Supporting evidence only. Not a final decision."
            for c in g1["retrieved_cases"]
        )
        assert g1["sla_days"] == 5
        assert g1["sla_risk"] == "ON_TRACK"

        # Scenario C: Jamb drainage complaint matches historical GRV-00025 / GRV-00294
        c1 = client.post(
            "/api/grievances",
            json={
                "original_text": "The drainage problem near Jamb has happened again.",
                "citizen_confirmed": True,
            },
        ).json()
        assert c1["category_id"] == "C008"
        assert c1["sla_days"] == 2
        assert c1["sla_risk"] == "AT_RISK"
        assert len(c1["retrieved_cases"]) >= 1
        assert c1["duplicate_score"] >= 0.65
        assert len(c1["possible_duplicates"]) >= 1

        # Submit a near-identical follow-up in Jamb -> score >= 0.85 -> PROBABLE_DUPLICATE
        # without silently merging either grievance ID!
        c2 = client.post(
            "/api/grievances",
            json={
                "original_text": "The drainage problem near Jamb has happened again.",
                "citizen_confirmed": True,
            },
        ).json()
        assert c2["grievance_id"] != c1["grievance_id"]
        assert c2["duplicate_score"] >= 0.85
        assert c2["policy_decision"] == "DUPLICATE_ALERT_HUMAN_REVIEW"
        assert c2["human_review_required"] is True
        assert c2["work_order_created"] is False
        related_ids = {d["related_grievance_id"] for d in c2["possible_duplicates"]}
        assert c1["grievance_id"] in related_ids

        # Verify both grievances remain distinct in DB and GrievanceDuplicate preserves both IDs
        factory = get_session_factory(get_settings())
        with factory() as session:
            assert session.get(Grievance, c1["grievance_id"]) is not None
            assert session.get(Grievance, c2["grievance_id"]) is not None
            dup_rows = (
                session.query(GrievanceDuplicate)
                .filter(GrievanceDuplicate.new_grievance_id == c2["grievance_id"])
                .all()
            )
            assert len(dup_rows) >= 1
    get_settings.cache_clear()
