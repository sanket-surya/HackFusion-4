"""Tests for statement-aligned LangGraph workflow, voice-in-graph, and lifecycle guards."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.db.models import AuditLog, Grievance, WorkOrder
from backend.app.db.session import get_session_factory
from backend.app.main import create_app


def _setup_test_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db_name: str
) -> TestClient:
    db_path = tmp_path / db_name
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    get_settings.cache_clear()
    return TestClient(create_app())


def test_medium_confidence_routes_to_human_review_without_work_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        with _setup_test_app(tmp_path, monkeypatch, "wf_medium.db") as client:
            resp = client.post(
                "/api/grievances",
                json={
                    "original_text": (
                        "There is a pothole near Pathrad. Two-wheelers have trouble passing."
                    ),
                    "citizen_confirmed": True,
                    "confidence_override": 0.75,
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["confidence_level"] == "MEDIUM"
            assert data["policy_decision"] == "OFFICER_REVIEW_RECOMMENDED"
            assert data["human_review_required"] is True
            assert data["status"] == "HUMAN_REVIEW_REQUIRED"
            assert data["work_order_created"] is False
            assert data["work_orders"] == []

            rq_resp = client.get("/api/review-queue", headers={"X-Demo-Role": "officer"})
            assert rq_resp.status_code == 200
            matching = [
                item for item in rq_resp.json() if item["grievance_id"] == data["grievance_id"]
            ]
            assert len(matching) == 1
            assert matching[0]["review_status"] == "PENDING"
    finally:
        get_settings.cache_clear()


def test_clarification_reintake_loop_updates_category_and_confidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        with _setup_test_app(tmp_path, monkeypatch, "wf_clarify.db") as client:
            draft_resp = client.post(
                "/api/intake/draft",
                json={"complaint_text": "There is a civic issue near Pathrad that needs help."},
            )
            assert draft_resp.status_code == 200
            draft = draft_resp.json()
            assert draft["category_id"] != "C008"
            assert (draft["confidence"] or 0.0) < 0.85

            submit_resp = client.post(
                "/api/grievances",
                json={
                    "thread_id": draft["thread_id"],
                    "citizen_confirmed": True,
                    "description": (
                        "Blocked drainage and overflowing drain water stagnating near Pathrad."
                    ),
                },
            )
            assert submit_resp.status_code == 200
            submitted = submit_resp.json()
            assert submitted["category_id"] == "C008"
            assert submitted["confidence_level"] == "HIGH"
            assert submitted["confidence"] is not None
            assert submitted["confidence"] >= 0.85
            assert submitted["confidence"] > (draft["confidence"] or 0.0)
    finally:
        get_settings.cache_clear()


def test_voice_intake_runs_in_langgraph_and_records_voice_span(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        with _setup_test_app(tmp_path, monkeypatch, "wf_voice.db") as client:
            voice_resp = client.post(
                "/api/intake/voice",
                json={
                    "transcript_override": (
                        "Streetlight is switched off on dark lane near Pathrad bus stand."
                    ),
                    "language": "en",
                },
            )
            assert voice_resp.status_code == 200
            voice_data = voice_resp.json()
            assert voice_data["category_id"] == "C009"
            assert voice_data["trace_id"]
            assert voice_data["transcription_mode"] == "transcript_supplied"

            trace_resp = client.get(f"/api/traces/{voice_data['trace_id']}")
            assert trace_resp.status_code == 200
            span_names = [s["span_name"] for s in trace_resp.json()["spans"]]
            assert "voice_transcription" in span_names
            assert "intake_generation" in span_names
    finally:
        get_settings.cache_clear()


def test_atomic_finalizer_and_ai_disclaimer_on_draft_and_grievance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        with _setup_test_app(tmp_path, monkeypatch, "wf_atomic.db") as client:
            draft_resp = client.post(
                "/api/intake/draft",
                json={
                    "complaint_text": (
                        "There is a pothole near Pathrad. Two-wheelers are having trouble."
                    )
                },
            )
            assert draft_resp.status_code == 200
            draft = draft_resp.json()
            assert draft["is_ai_recommendation"] is True
            assert "advisory" in draft["ai_disclaimer"].lower()

            submit_resp = client.post(
                "/api/grievances",
                json={
                    "thread_id": draft["thread_id"],
                    "citizen_confirmed": True,
                },
            )
            assert submit_resp.status_code == 200
            submitted = submit_resp.json()
            assert submitted["is_ai_recommendation"] is True
            assert submitted["ai_disclaimer"] == draft["ai_disclaimer"]
            assert submitted["work_order_created"] is True
            assert len(submitted["work_orders"]) == 1
            assert len(submitted["audit_event_ids"]) >= 3

            factory = get_session_factory(get_settings())
            with factory() as session:
                grv = session.get(Grievance, submitted["grievance_id"])
                assert grv is not None
                wos = list(
                    session.query(WorkOrder)
                    .filter(WorkOrder.grievance_id == submitted["grievance_id"])
                    .all()
                )
                audits = list(
                    session.query(AuditLog)
                    .filter(AuditLog.grievance_id == submitted["grievance_id"])
                    .all()
                )
                assert len(wos) == 1
                assert len(audits) == len(submitted["audit_event_ids"])
    finally:
        get_settings.cache_clear()


def test_lifecycle_guards_reject_invalid_review_status_and_premature_sensitive_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        with _setup_test_app(tmp_path, monkeypatch, "wf_lifecycle.db") as client:
            sens_resp = client.post(
                "/api/grievances",
                json={
                    "original_text": (
                        "Confidential women-safety concern near Main Chowk requiring protection."
                    ),
                    "citizen_confirmed": True,
                },
            )
            assert sens_resp.status_code == 200
            sens = sens_resp.json()
            assert sens["sensitive"] is True
            assert sens["human_review_required"] is True

            premature_close = client.patch(
                f"/api/grievances/{sens['grievance_id']}/status",
                headers={"X-Demo-Role": "officer"},
                json={"status": "CLOSED", "note": "Attempting premature closure"},
            )
            assert premature_close.status_code in {400, 409}

            rq_items = client.get("/api/review-queue", headers={"X-Demo-Role": "officer"}).json()
            pending_item = next(
                item for item in rq_items if item["grievance_id"] == sens["grievance_id"]
            )
            bad_status_action = client.post(
                f"/api/review-queue/{pending_item['id']}/action",
                headers={"X-Demo-Role": "officer"},
                json={
                    "action": "APPROVE",
                    "decision_summary": "Testing invalid status guard",
                    "new_status": "INVALID_STATUS_XYZ",
                },
            )
            assert bad_status_action.status_code == 400
    finally:
        get_settings.cache_clear()
