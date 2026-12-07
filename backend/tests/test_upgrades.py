"""Tests for upgraded Langfuse 5.2 OTEL, JWT auth, sentiment/scope, incidents & hotspots."""

from __future__ import annotations

from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import create_app
from backend.app.observability.langfuse_client import TraceSession, load_trace


def test_langfuse_v5_otel_trace_id_and_sanitization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    settings = get_settings()

    ts = TraceSession(grievance_id="GRV-LIVE-TEST1234", settings=settings)
    assert len(ts.otel_trace_id) == 32
    assert ts.trace_id == f"trace-{ts.otel_trace_id}"

    span = ts.record_span(
        "policy_gate",
        latency_ms=2.5,
        attributes={
            "policy_decision": "ROUTINE_ELIGIBLE",
            "chain_of_thought": "secret reasoning must be stripped",
        },
    )
    assert "chain_of_thought" not in span["attributes"]
    assert span["attributes"]["observation_type"] == "guardrail"

    loaded = load_trace(ts.trace_id, settings=settings)
    assert loaded is not None
    assert loaded["spans"][0]["span_name"] == "policy_gate"
    get_settings.cache_clear()


def test_jwt_auth_enforced_when_demo_auth_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p_jwt.db"
    secret = "test-hackfusion-jwt-secret-32-chars!"  # noqa: S105
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "false")
    monkeypatch.setenv("JWT_SECRET", secret)
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        # Missing JWT -> 401 when DEMO_AUTH_ENABLED=false
        assert client.get("/api/review-queue").status_code == 401

        citizen_token = jwt.encode(
            {"sub": "cit-99", "user_role": "citizen"}, secret, algorithm="HS256"
        )
        officer_token = jwt.encode(
            {"sub": "off-01", "user_role": "officer"}, secret, algorithm="HS256"
        )

        # Citizen token cannot open review queue -> 403
        assert (
            client.get(
                "/api/review-queue",
                headers={"Authorization": f"Bearer {citizen_token}"},
            ).status_code
            == 403
        )

        # Officer token succeeds -> 200
        assert (
            client.get(
                "/api/review-queue",
                headers={"Authorization": f"Bearer {officer_token}"},
            ).status_code
            == 200
        )
    get_settings.cache_clear()


def test_upgrades_sentiment_policy_receipt_incidents_notifications_and_hotspots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p_upg.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        # 1. Routine draft + edited location re-parse on submit
        draft = client.post(
            "/api/intake/draft",
            json={
                "complaint_text": (
                    "There is a pothole near Pathrad. Two-wheelers are having difficulty passing."
                )
            },
        ).json()
        assert draft["sentiment"] in {"CONCERNED", "URGENT", "CALM", "DISTRESSED"}
        assert draft["affected_scope"] in {"INDIVIDUAL", "LOCALITY", "PUBLIC_HAZARD"}

        sub_a = client.post(
            "/api/grievances",
            json={
                "thread_id": draft["thread_id"],
                "citizen_confirmed": True,
                "location": "Pathrad, Himayatnagar",
            },
        ).json()
        assert sub_a["taluka"] == "Himayatnagar"
        assert sub_a["locality"] == "Pathrad"
        assert sub_a["policy_receipt"] is not None
        assert "ROUTINE_ELIGIBLE" in sub_a["policy_receipt"]["rules_triggered"]

        # 2. Sensitive case masked in ordinary officer_basic review queue
        sens = client.post(
            "/api/grievances",
            json={
                "original_text": "I want to confidentially report a women-safety concern.",
                "citizen_confirmed": True,
            },
        ).json()
        assert sens["sentiment"] == "DISTRESSED"

        basic_rq = client.get(
            "/api/review-queue?status=ALL",
            headers={"X-Demo-Role": "officer_basic"},
        )
        assert basic_rq.status_code == 200
        basic_item = next(
            x for x in basic_rq.json() if x["grievance_id"] == sens["grievance_id"]
        )
        assert "women-safety" not in basic_item["redacted_summary"].lower()

        # officer_basic cannot execute review actions (403)
        assert (
            client.post(
                f"/api/review-queue/{basic_item['id']}/action",
                headers={"X-Demo-Role": "officer_basic"},
                json={"action": "APPROVE", "decision_summary": "Attempted basic action"},
            ).status_code
            == 403
        )

        # 3. Duplicate cluster -> GET /api/incidents
        client.post(
            "/api/grievances",
            json={
                "original_text": "The drainage problem near Jamb has happened again.",
                "citizen_confirmed": True,
            },
        )
        client.post(
            "/api/grievances",
            json={
                "original_text": "The drainage problem near Jamb has happened again.",
                "citizen_confirmed": True,
            },
        )
        inc_resp = client.get("/api/incidents", headers={"X-Demo-Role": "officer"})
        assert inc_resp.status_code == 200
        incidents = inc_resp.json()
        assert len(incidents) >= 1
        assert all(len(i["linked_grievance_ids"]) >= 2 for i in incidents)

        # 4. Simulated notifications never dispatched externally
        notif_resp = client.get("/api/notifications", headers={"X-Demo-Role": "officer"})
        assert notif_resp.status_code == 200
        notifs = notif_resp.json()
        assert len(notifs) >= 2
        assert all(n["is_simulated"] is True for n in notifs)
        assert all(n["dispatched_externally"] is False for n in notifs)

        # 5. Taluka hotspots endpoint
        hot_resp = client.get("/api/analytics/hotspots")
        assert hot_resp.status_code == 200
        hotspots = hot_resp.json()
        assert len(hotspots) >= 1
        assert hotspots[0]["hotspot_risk"] in {"HIGH", "MODERATE", "LOW"}

        # 6. Audit events record model_name on AI steps
        aud_resp = client.get(f"/api/grievances/{sub_a['grievance_id']}/audit")
        assert aud_resp.status_code == 200
        assert any(ev.get("model_name") for ev in aud_resp.json())
    get_settings.cache_clear()


def test_workflow_idempotency_priority_sync_and_middleware(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p_idempotent.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        # 1. Middleware headers + root (JSON & browser HTML) + /portal + /api/health alias
        root = client.get("/")
        assert root.status_code == 200
        assert root.json()["docs_url"] == "/docs"
        assert root.json()["portal_url"] == "/portal"
        browser_root = client.get("/", headers={"Accept": "text/html,application/xhtml+xml"})
        assert browser_root.status_code == 200
        assert "Sutra" in browser_root.text
        portal_page = client.get("/portal")
        assert portal_page.status_code == 200
        assert "/api/intake/draft" in portal_page.text
        health = client.get("/api/health", headers={"X-Request-ID": "req-verify-01"})
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.headers["X-Request-ID"] == "req-verify-01"
        assert float(health.headers["X-Process-Time-Ms"]) >= 0.0

        # 2. PUBLIC_HAZARD priority preserved + category override syncs subcategory
        draft = client.post(
            "/api/intake/draft",
            json={
                "complaint_text": (
                    "Severe flooding and pothole near Pathrad is hazardous for commuters."
                )
            },
        ).json()
        assert draft["affected_scope"] == "PUBLIC_HAZARD"
        assert draft["priority"] in {"HIGH", "CRITICAL"}

        first_submit = client.post(
            "/api/grievances",
            json={
                "thread_id": draft["thread_id"],
                "citizen_confirmed": True,
                "category_id": "C002",
            },
        )
        assert first_submit.status_code == 200
        first_data = first_submit.json()
        assert first_data["category_id"] == "C002"
        assert first_data["subcategory"] != draft["subcategory"]
        assert first_data["priority"] in {"HIGH", "CRITICAL"}

        # 3. Repeating submission of completed thread_id is strictly idempotent
        second_submit = client.post(
            "/api/grievances",
            json={
                "thread_id": draft["thread_id"],
                "citizen_confirmed": True,
                "category_id": "C002",
            },
        )
        assert second_submit.status_code == 200
        assert second_submit.json()["grievance_id"] == first_data["grievance_id"]

        wo_resp = client.get(
            f"/api/work-orders?grievance_id={first_data['grievance_id']}"
        )
        assert wo_resp.status_code == 200
        assert len(wo_resp.json()) == 1
    get_settings.cache_clear()
