"""Tests for dual-model failover, circuit breaker, voice intake, status, metrics, and HITL."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import create_app
from backend.app.services.circuit_breaker import CircuitBreaker, get_circuit_breaker
from backend.app.services.intake_llm import _build_provider_chain
from backend.app.services.redaction import REDACTED_TEXT


def test_dual_model_failover_chain_and_circuit_breaker() -> None:
    get_settings.cache_clear()
    cfg = get_settings().model_copy(
        update={
            "llm_provider": "gemini",
            "google_api_key": "fake-gemini-key",
            "openai_api_key": "fake-openai-key",
        }
    )
    chain = _build_provider_chain(cfg, "gemini")
    assert chain == [("gemini", cfg.gemini_model), ("openai", cfg.openai_model)]

    breaker = CircuitBreaker(failure_threshold=3, recovery_timeout_s=60.0, name="test-llm")
    assert breaker.state == "CLOSED"

    def _always_fail() -> str:
        raise RuntimeError("upstream error")

    for _ in range(3):
        out = breaker.call(_always_fail, fallback=lambda: "fallback-ok")
        assert out == "fallback-ok"

    assert breaker.state == "OPEN"
    assert breaker.failure_count == 3
    assert breaker.call(_always_fail, fallback=lambda: "fast-fallback") == "fast-fallback"
    breaker.reset()
    assert breaker.state == "CLOSED"
    get_settings.cache_clear()


def test_voice_status_metrics_and_officer_approve_work_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "improvements.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    get_settings.cache_clear()
    get_circuit_breaker().reset()

    app = create_app()
    with TestClient(app) as client:
        # 1. Voice intake with base64 audio (Marathi filename triggers deterministic MR transcript)
        audio_b64 = base64.b64encode(b"RIFF....WAVEfmt dummy-audio").decode("ascii")
        voice_resp = client.post(
            "/api/intake/voice",
            json={
                "audio_base64": audio_b64,
                "audio_filename": "marathi_drain.wav",
                "language": "mr",
                "location_hint": "Pathrad",
            },
        )
        assert voice_resp.status_code == 200
        voice_data = voice_resp.json()
        assert voice_data["transcription_mode"] == "mock_voice_transcriber"
        assert voice_data["language"] == "mr"
        assert voice_data["category_id"] == "C008"

        # Invalid base64 audio returns HTTP 400
        bad_voice = client.post(
            "/api/intake/voice",
            json={"audio_base64": "!!!not-base64!!!"},
        )
        assert bad_voice.status_code == 400

        # 2. Submit a low-confidence grievance -> queued for human review -> officer APPROVE
        low_conf = client.post(
            "/api/grievances",
            json={
                "original_text": "There is an urgent pothole near Pathrad bus stop.",
                "citizen_confirmed": True,
                "confidence_override": 0.40,
            },
        )
        assert low_conf.status_code == 200
        low_data = low_conf.json()
        gid = low_data["grievance_id"]
        assert low_data["human_review_required"] is True
        assert low_data["work_order_created"] is False

        # Citizen status tracking shows timeline and SLA estimate
        st_resp = client.get(
            f"/api/intake/status/{gid}", headers={"X-Demo-Role": "citizen"}
        )
        assert st_resp.status_code == 200
        st_data = st_resp.json()
        assert st_data["grievance_id"] == gid
        assert st_data["work_order_created"] is False
        assert len(st_data["timeline"]) >= 2

        # Officer approves review item -> creates simulated work order automatically
        rq_items = client.get(
            "/api/review-queue", headers={"X-Demo-Role": "officer"}
        ).json()
        target_item = next(item for item in rq_items if item["grievance_id"] == gid)
        approve_resp = client.post(
            f"/api/review-queue/{target_item['id']}/action",
            headers={"X-Demo-Role": "officer"},
            json={
                "action": "APPROVE",
                "decision_summary": "Verified locality and approved road repair dispatch.",
            },
        )
        assert approve_resp.status_code == 200
        assert approve_resp.json()["review_status"] == "APPROVED"
        assert approve_resp.json()["grievance_status"] == "OFFICER_APPROVED"

        # Confirm status endpoint now shows work order created & SLA details
        st_after = client.get(f"/api/intake/status/{gid}").json()
        assert st_after["work_order_created"] is True
        assert len(st_after["work_order_ids"]) == 1
        assert st_after["due_date"] is not None

        # 3. Sensitive grievance status timeline is redacted for anonymous citizen role
        sens_g = client.post(
            "/api/grievances",
            json={
                "original_text": "Confidential women-safety harassment complaint near Market.",
                "citizen_confirmed": True,
            },
        ).json()
        sens_status = client.get(
            f"/api/intake/status/{sens_g['grievance_id']}",
            headers={"X-Demo-Role": "citizen"},
        ).json()
        assert sens_status["redacted_for_viewer"] is True
        assert all(
            step["summary"] == REDACTED_TEXT for step in sens_status["timeline"]
        )

        # 4. Operations KPI metrics endpoint
        metrics_resp = client.get("/api/operations/metrics")
        assert metrics_resp.status_code == 200
        m = metrics_resp.json()
        assert m["total_grievances"] >= 2
        assert m["work_orders_created"] >= 1
        assert m["circuit_breaker"] == "CLOSED"
        assert m["llm_mode"] == "mock_local_structured"
        assert client.get("/api/analytics/metrics").status_code == 200
    get_settings.cache_clear()
