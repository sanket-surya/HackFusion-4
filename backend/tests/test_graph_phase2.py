"""Phase 2 vertical slice tests: intake draft, confirmation pause/resume, policy, Langfuse."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import create_app
from backend.app.observability.langfuse_client import load_trace


def test_phase2_routine_draft_confirm_and_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p2_routine.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        draft_resp = client.post(
            "/api/intake/draft",
            json={
                "complaint_text": (
                    "There is a pothole near Pathrad. Two-wheelers are having difficulty passing."
                )
            },
        )
        assert draft_resp.status_code == 200
        draft = draft_resp.json()
        assert draft["category_id"] == "C001"
        assert draft["department_id"] == "D001"
        assert draft["confirmation_required"] is True
        assert draft["confidence_level"] == "HIGH"
        assert draft["confidence"] >= 0.85
        assert draft["trace_id"]

        submit_resp = client.post(
            "/api/grievances",
            json={"thread_id": draft["thread_id"], "citizen_confirmed": True},
        )
        assert submit_resp.status_code == 200
        g = submit_resp.json()
        assert g["grievance_id"] == draft["grievance_id"]
        assert g["policy_decision"] == "ROUTINE_ELIGIBLE"
        assert g["work_order_created"] is True
        assert g["department_id"] == "D001"
        assert len(g["audit_event_ids"]) >= 3

        trace = load_trace(g["trace_id"], settings=get_settings())
        assert trace is not None
        span_names = [s["span_name"] for s in trace["spans"]]
        assert "intake_generation" in span_names
        assert "policy_gate" in span_names
        assert "final_status" in span_names
    get_settings.cache_clear()


def test_phase2_sensitive_case_blocks_work_order_and_routes_human_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p2_sensitive.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        draft = client.post(
            "/api/intake/draft",
            json={"complaint_text": "I want to confidentially report a women-safety concern."},
        ).json()
        assert draft["category_id"] == "C017"
        assert draft["sensitive"] is True
        assert draft["identity_hiding"] is True
        assert draft["auto_resolution_allowed"] is False

        g = client.post(
            "/api/grievances",
            json={"thread_id": draft["thread_id"], "citizen_confirmed": True},
        ).json()
        assert g["policy_decision"] == "HUMAN_REVIEW_REQUIRED"
        assert g["human_review_required"] is True
        assert g["work_order_created"] is False
        assert g["status"] == "HUMAN_REVIEW_REQUIRED"
        assert g["work_orders"] == []
    get_settings.cache_clear()
