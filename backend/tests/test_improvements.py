"""Tests for Neon readiness, security hardening, unified LangGraph, RRF, breakers, and evals."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings, get_settings
from backend.app.db.checkpointer import SqlAlchemyCheckpointSaver
from backend.app.db.session import get_session_factory, init_db
from backend.app.evals.run_evals import run_eval_suite
from backend.app.main import create_app
from backend.app.services.circuit_breaker import (
    CircuitBreaker,
    get_all_breaker_states,
    get_circuit_breaker,
)
from backend.app.services.intake_llm import _build_provider_chain
from backend.app.services.redaction import REDACTED_TEXT
from scripts.seed_datasets import seed_database


def test_dual_model_failover_chain_and_per_provider_breakers() -> None:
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

    # Per-provider breakers stay isolated: tripping gemini does not open openai
    gem = get_circuit_breaker("gemini")
    oai = get_circuit_breaker("openai")
    gem.reset()
    oai.reset()
    for _ in range(3):
        gem.call(_always_fail, fallback=lambda: "err")
    states = get_all_breaker_states()
    assert states["gemini"]["state"] == "OPEN"
    assert states["openai"]["state"] == "CLOSED"
    gem.reset()
    get_settings.cache_clear()


def test_neon_config_and_sql_checkpoint_resume_across_instances(tmp_path: Path) -> None:
    pool_url = (
        "postgresql+psycopg://u:p@ep-cool-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require"
    )
    direct_url = (
        "postgresql+psycopg://u:p@ep-cool.us-east-2.aws.neon.tech/neondb?sslmode=require"
    )
    test_secret = "neon-jwt-secret-32-chars-minimum!!"  # noqa: S105
    neon_cfg = Settings(
        database_url=pool_url,
        database_direct_url=direct_url,
        jwt_secret=test_secret,
        local_data_dir=str(tmp_path),
    )
    assert neon_cfg.is_postgres is True
    assert neon_cfg.is_neon_pooler is True
    assert "-pooler" not in neon_cfg.resolved_direct_database_url
    assert neon_cfg.resolved_jwt_secret == test_secret

    # Verify SqlAlchemyCheckpointSaver hydrates from SQLite/Postgres across fresh saver instances
    db_path = tmp_path / "ckpt_restart.db"
    local_cfg = Settings(
        database_url=f"sqlite:///{db_path.as_posix()}",
        local_data_dir=str(tmp_path),
        llm_provider="mock",
    )
    init_db(local_cfg)
    factory = get_session_factory(local_cfg)
    with factory() as session:
        seed_database(session, settings=local_cfg)
        saver1 = SqlAlchemyCheckpointSaver(session)
        from langgraph.types import Command

        from backend.app.graph.workflow import build_grievance_graph

        graph1 = build_grievance_graph(session, local_cfg, checkpointer=saver1)
        cfg1 = {"configurable": {"thread_id": "thr-restart-01"}}
        graph1.invoke(
            {
                "thread_id": "thr-restart-01",
                "grievance_id": "GRV-LIVE-RESTART1",
                "citizen_id": "demo-citizen",
                "original_text": "There is a pothole near Pathrad. Two-wheelers struggle.",
                "language": "en",
                "citizen_confirmed": False,
                "disputed": False,
                "audit_event_ids": [],
                "errors": [],
                "retrieved_cases": [],
                "possible_duplicates": [],
                "duplicate_score": 0.0,
            },
            config=cfg1,
        )
        session.commit()

    # Simulate new server process / fresh session + fresh SqlAlchemyCheckpointSaver
    with factory() as session2:
        saver2 = SqlAlchemyCheckpointSaver(session2)
        graph2 = build_grievance_graph(session2, local_cfg, checkpointer=saver2)
        out = graph2.invoke(
            Command(resume={"citizen_confirmed": True}),
            config={"configurable": {"thread_id": "thr-restart-01"}},
        )
        assert out["grievance_id"] == "GRV-LIVE-RESTART1"
        assert out["work_order_created"] is True


def test_voice_status_metrics_redaction_and_officer_work_orders(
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
        # 1. Voice intake with Marathi base64 audio keeps clean Marathi description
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
        assert "drain" not in voice_data["description"].lower()

        # Invalid base64 audio returns HTTP 400
        bad_voice = client.post(
            "/api/intake/voice",
            json={"audio_base64": "!!!not-base64!!!"},
        )
        assert bad_voice.status_code == 400

        # 2. Low-confidence grievance -> human review -> officer APPROVE -> WorkOrder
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

        st_resp = client.get(
            f"/api/intake/status/{gid}", headers={"X-Demo-Role": "citizen"}
        )
        assert st_resp.status_code == 200
        assert st_resp.json()["work_order_created"] is False
        assert len(st_resp.json()["timeline"]) >= 2

        rq_items = client.get(
            "/api/review-queue", headers={"X-Demo-Role": "officer"}
        ).json()
        target_item = next(item for item in rq_items if item["grievance_id"] == gid)
        assert target_item["sentiment"] in {"CALM", "CONCERNED", "DISTRESSED", "URGENT"}
        assert target_item["affected_scope"] in {"INDIVIDUAL", "LOCALITY", "PUBLIC_HAZARD"}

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

        st_after = client.get(f"/api/intake/status/{gid}").json()
        assert st_after["work_order_created"] is True
        assert len(st_after["work_order_ids"]) == 1
        assert st_after["due_date"] is not None

        # 3. Sensitive case security: audit, duplicates, draft traces, and spoofed header guard
        sens_draft = client.post(
            "/api/intake/draft",
            json={
                "complaint_text": "Confidential women-safety harassment complaint near Market.",
            },
        ).json()
        # Even before submit, paused draft trace is sanitized for citizen viewers
        draft_trace_pub = client.get(
            f"/api/traces/{sens_draft['grievance_id']}",
            headers={"X-Demo-Role": "citizen"},
        )
        assert draft_trace_pub.status_code == 200
        assert draft_trace_pub.json()["langfuse_url"] is None
        for sp in draft_trace_pub.json()["spans"]:
            assert "category_suggestion" not in sp["attributes"]

        sens_g = client.post(
            "/api/grievances",
            json={
                "thread_id": sens_draft["thread_id"],
                "citizen_confirmed": True,
            },
        ).json()
        sens_id = sens_g["grievance_id"]

        # Spoofing X-Demo-Role: citizen_owner MUST NOT bypass redaction
        spoofed = client.get(
            f"/api/grievances/{sens_id}",
            headers={"X-Demo-Role": "citizen_owner"},
        ).json()
        assert spoofed["redacted_for_viewer"] is True

        # Audit endpoints mask sensitive summaries for public callers
        sens_aud = client.get(
            f"/api/grievances/{sens_id}/audit",
            headers={"X-Demo-Role": "citizen"},
        ).json()
        assert len(sens_aud) >= 2
        assert all(ev["output_summary"] == REDACTED_TEXT for ev in sens_aud)

        # Duplicates endpoint blocks public callers on protected cases
        assert (
            client.get(
                f"/api/grievances/{sens_id}/duplicates",
                headers={"X-Demo-Role": "citizen"},
            ).status_code
            == 403
        )

        # POST /api/work-orders requires officer and redacts public summary if sensitive
        assert (
            client.post(
                "/api/work-orders",
                headers={"X-Demo-Role": "citizen"},
                json={"grievance_id": sens_id},
            ).status_code
            == 403
        )
        sens_wo = client.post(
            "/api/work-orders",
            headers={"X-Demo-Role": "officer"},
            json={"grievance_id": sens_id},
        )
        assert sens_wo.status_code == 200
        pub_wos = client.get(
            f"/api/work-orders?grievance_id={sens_id}",
            headers={"X-Demo-Role": "citizen"},
        ).json()
        assert len(pub_wos) == 1
        assert pub_wos[0]["summary"] == REDACTED_TEXT

        # Citizen status endpoint redacts sensitive timeline
        sens_status = client.get(
            f"/api/intake/status/{sens_id}",
            headers={"X-Demo-Role": "citizen"},
        ).json()
        assert sens_status["redacted_for_viewer"] is True
        assert all(
            step["summary"] == REDACTED_TEXT for step in sens_status["timeline"]
        )

        # 4. Operations KPI metrics + trace lookup by grievance_id
        metrics_resp = client.get("/api/operations/metrics")
        assert metrics_resp.status_code == 200
        m = metrics_resp.json()
        assert m["total_grievances"] >= 2
        assert m["work_orders_created"] >= 2
        assert m["circuit_breaker"] == "CLOSED"
        assert client.get("/api/analytics/metrics").status_code == 200

        # Health endpoint runs initial SLA monitor tick at startup
        hlt = client.get("/api/health").json()
        assert "providers" in hlt["checks"]["llm_provider"]

        # Eval harness passes all benchmark cases
        eval_res = run_eval_suite()
        assert eval_res["passed"] == eval_res["total"]
    get_settings.cache_clear()
