"""Tests for confidence thresholds and deterministic database-backed policy rules."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.db.session import get_session_factory, init_db
from backend.app.policy.confidence import evaluate_confidence
from backend.app.policy.rules import evaluate_policy_gate
from scripts.seed_datasets import seed_database


def _seeded_session(tmp_path: Path) -> Session:
    db_path = tmp_path / "policy.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path.as_posix()}",
        local_data_dir=str(tmp_path),
    )
    init_db(settings)
    factory = get_session_factory(settings)
    session = factory()
    seed_database(session, settings=settings)
    return session


def test_confidence_thresholds_and_invalid_values() -> None:
    assert evaluate_confidence(0.91) == (0.91, "HIGH")
    assert evaluate_confidence(0.85) == (0.85, "HIGH")
    assert evaluate_confidence(0.75) == (0.75, "MEDIUM")
    assert evaluate_confidence(0.70) == (0.70, "MEDIUM")
    assert evaluate_confidence(0.69) == (0.69, "LOW")
    assert evaluate_confidence(0.0) == (0.0, "LOW")
    assert evaluate_confidence(None) == (None, "INVALID")
    assert evaluate_confidence("not-a-number") == (None, "INVALID")
    assert evaluate_confidence(True) == (None, "INVALID")
    assert evaluate_confidence(-0.1) == (None, "INVALID")
    assert evaluate_confidence(1.05) == (None, "INVALID")
    assert evaluate_confidence(float("nan")) == (None, "INVALID")


def test_policy_reads_db_flags_for_sensitive_and_identity_hiding(tmp_path: Path) -> None:
    with _seeded_session(tmp_path) as session:
        # Even HIGH confidence (0.99) must route C017 to HUMAN_REVIEW_REQUIRED
        res = evaluate_policy_gate(
            session,
            category_id="C017",
            raw_confidence=0.99,
            citizen_confirmed=True,
            disputed=False,
            description="Confidential women-safety concern.",
            location="Nanded",
            missing_information=[],
        )
        assert res.policy_decision == "HUMAN_REVIEW_REQUIRED"
        assert res.human_review_required is True
        assert res.sensitive is True
        assert res.identity_hiding is True
        assert res.auto_resolution_allowed is False
        assert "SENSITIVE_CATEGORY" in res.blocking_flags
        assert "IDENTITY_HIDING_CATEGORY" in res.blocking_flags

        # C010 (Exposed wire) also flagged in DB as sensitive + identity_hiding
        res_c010 = evaluate_policy_gate(
            session,
            category_id="C010",
            raw_confidence=0.95,
            citizen_confirmed=True,
            disputed=False,
            description="Live exposed cable on lane.",
            location="Pathrad",
            missing_information=[],
        )
        assert res_c010.policy_decision == "HUMAN_REVIEW_REQUIRED"
        assert res_c010.sensitive is True


def test_policy_blocks_low_invalid_disputed_missing_and_unconfirmed(tmp_path: Path) -> None:
    with _seeded_session(tmp_path) as session:
        # Routine C001 confirmed + HIGH -> ROUTINE_ELIGIBLE
        ok = evaluate_policy_gate(
            session,
            category_id="C001",
            raw_confidence=0.91,
            citizen_confirmed=True,
            disputed=False,
            description="Pothole near Pathrad.",
            location="Pathrad, Himayatnagar",
            missing_information=[],
        )
        assert ok.policy_decision == "ROUTINE_ELIGIBLE"
        assert ok.human_review_required is False

        # Missing confidence -> INVALID -> HUMAN_REVIEW_REQUIRED
        inv = evaluate_policy_gate(
            session,
            category_id="C001",
            raw_confidence=None,
            citizen_confirmed=True,
            disputed=False,
            description="Pothole near Pathrad.",
            location="Pathrad",
            missing_information=[],
        )
        assert inv.policy_decision == "HUMAN_REVIEW_REQUIRED"
        assert inv.confidence_level == "INVALID"

        # Low confidence -> HUMAN_REVIEW_REQUIRED
        low = evaluate_policy_gate(
            session,
            category_id="C001",
            raw_confidence=0.52,
            citizen_confirmed=True,
            disputed=False,
            description="Pothole near Pathrad.",
            location="Pathrad",
            missing_information=[],
        )
        assert low.policy_decision == "HUMAN_REVIEW_REQUIRED"
        assert low.confidence_level == "LOW"

        # Disputed -> HUMAN_REVIEW_REQUIRED
        disp = evaluate_policy_gate(
            session,
            category_id="C001",
            raw_confidence=0.94,
            citizen_confirmed=True,
            disputed=True,
            description="Pothole near Pathrad.",
            location="Pathrad",
            missing_information=[],
        )
        assert disp.policy_decision == "HUMAN_REVIEW_REQUIRED"
        assert "DISPUTED_CASE" in disp.blocking_flags

        # Unconfirmed -> AWAITING_CITIZEN_CONFIRMATION
        unconf = evaluate_policy_gate(
            session,
            category_id="C001",
            raw_confidence=0.92,
            citizen_confirmed=False,
            disputed=False,
            description="Pothole near Pathrad.",
            location="Pathrad",
            missing_information=[],
        )
        assert unconf.policy_decision == "AWAITING_CITIZEN_CONFIRMATION"
        assert unconf.human_review_required is True
