"""Phase 4 full REST API tests: redaction, officer review queue, work orders, audit, disputes."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import create_app


def test_phase4_api_full_lifecycle_redaction_and_officer_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p4_full.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        # 1. Submit Scenario A (routine pothole) and Scenario B (sensitive women safety)
        routine = client.post(
            "/api/grievances",
            json={
                "original_text": (
                    "There is a pothole near Pathrad. Two-wheelers are having difficulty passing."
                ),
                "citizen_confirmed": True,
            },
        ).json()
        routine_id = routine["grievance_id"]
        assert routine["work_order_created"] is True

        sensitive = client.post(
            "/api/grievances",
            json={
                "original_text": (
                    "I want to confidentially report a women-safety concern near Main Chowk."
                ),
                "citizen_confirmed": True,
            },
        ).json()
        sensitive_id = sensitive["grievance_id"]
        assert sensitive["sensitive"] is True
        assert sensitive["work_order_created"] is False

        # 2. Public/citizen view MUST redact sensitive original_text and location
        pub_sensitive = client.get(
            f"/api/grievances/{sensitive_id}",
            headers={"X-Demo-Role": "citizen"},
        ).json()
        assert pub_sensitive["redacted_for_viewer"] is True
        assert "Main Chowk" not in pub_sensitive["original_text"]
        assert "women-safety" not in pub_sensitive["original_text"].lower()
        assert pub_sensitive["location"] == "[PROTECTED LOCATION]"
        assert pub_sensitive["taluka"] is None
        assert pub_sensitive["retrieved_cases"] == []

        # Public list endpoint must also redact sensitive record while showing routine record
        pub_list = client.get("/api/grievances", headers={"X-Demo-Role": "citizen"}).json()
        pub_map = {item["grievance_id"]: item for item in pub_list}
        assert pub_map[sensitive_id]["redacted_for_viewer"] is True
        assert pub_map[routine_id]["redacted_for_viewer"] is False

        # Officer view sees full sensitive text
        off_sensitive = client.get(
            f"/api/grievances/{sensitive_id}",
            headers={"X-Demo-Role": "officer"},
        ).json()
        assert off_sensitive["redacted_for_viewer"] is False
        assert "women-safety" in off_sensitive["original_text"].lower()

        # History route remains intact and does not collide with /{grievance_id}
        hist = client.get("/api/grievances/history?limit=5")
        assert hist.status_code == 200
        assert len(hist.json()) == 5

        # 3. Officer-only protection on review queue and global audit logs
        rq_forbid = client.get("/api/review-queue", headers={"X-Demo-Role": "citizen"})
        assert rq_forbid.status_code == 403
        assert client.get("/api/audit-logs", headers={"X-Demo-Role": "citizen"}).status_code == 403

        rq_resp = client.get("/api/review-queue", headers={"X-Demo-Role": "officer"})
        assert rq_resp.status_code == 200
        rq_items = rq_resp.json()
        sens_item = next(item for item in rq_items if item["grievance_id"] == sensitive_id)
        assert sens_item["sensitive"] is True
        assert sens_item["review_status"] == "PENDING"

        # Officer single item + action (ESCALATE)
        detail_rq = client.get(
            f"/api/review-queue/{sens_item['id']}", headers={"X-Demo-Role": "officer"}
        )
        assert detail_rq.status_code == 200

        act_resp = client.post(
            f"/api/review-queue/{sens_item['id']}/action",
            headers={"X-Demo-Role": "officer", "X-Demo-Actor": "collector-nanded"},
            json={
                "action": "ESCALATE",
                "decision_summary": "Escalated to Women Safety Cell for confidential inquiry.",
            },
        )
        assert act_resp.status_code == 200
        acted = act_resp.json()
        assert acted["review_status"] == "ESCALATED"
        assert acted["grievance_status"] == "ESCALATED_TO_SENIOR_OFFICER"

        # 4. Work orders are strictly simulated and absent for sensitive grievances
        wos = client.get("/api/work-orders").json()
        assert len(wos) >= 1
        assert all(w["is_simulated"] is True for w in wos)
        assert all(w["grievance_id"] != sensitive_id for w in wos)

        # 5. SLA and audit endpoints + zero chain-of-thought check
        sla_resp = client.get(f"/api/grievances/{routine_id}/sla")
        assert sla_resp.status_code == 200
        assert sla_resp.json()["is_recommendation"] is True

        aud_resp = client.get(f"/api/grievances/{sensitive_id}/audit")
        assert aud_resp.status_code == 200
        aud_events = aud_resp.json()
        assert len(aud_events) >= 3
        for ev in aud_events:
            summary_l = ev["output_summary"].lower()
            assert "chain_of_thought" not in summary_l
            assert "chain-of-thought" not in summary_l

        # Global audit endpoint works for officer
        all_aud = client.get("/api/audit-logs", headers={"X-Demo-Role": "officer"})
        assert all_aud.status_code == 200
        assert len(all_aud.json()) >= 3

        # 6. Officer department assignment + Citizen dispute escalation flow
        assert (
            client.patch(
                f"/api/grievances/{routine_id}/assign",
                headers={"X-Demo-Role": "citizen"},
                json={"department_id": "D001"},
            ).status_code
            == 403
        )
        assign_ok = client.patch(
            f"/api/grievances/{routine_id}/assign",
            headers={"X-Demo-Role": "officer"},
            json={"department_id": "D001", "note": "Verified ward engineer routing."},
        )
        assert assign_ok.status_code == 200
        assert assign_ok.json()["department_id"] == "D001"

        # Citizen disputes routine decision -> queued to HUMAN_REVIEW_REQUIRED
        dispute_resp = client.patch(
            f"/api/grievances/{routine_id}/status",
            headers={"X-Demo-Role": "citizen"},
            json={
                "status": "HUMAN_REVIEW_REQUIRED",
                "disputed": True,
                "note": "Wrong road stretch tagged.",
            },
        )
        assert dispute_resp.status_code == 200
        disputed_g = dispute_resp.json()
        assert disputed_g["disputed"] is True
        assert disputed_g["human_review_required"] is True
        assert disputed_g["status"] == "HUMAN_REVIEW_REQUIRED"

        # Verify duplicates endpoint works
        dups_resp = client.get(f"/api/grievances/{routine_id}/duplicates")
        assert dups_resp.status_code == 200
    get_settings.cache_clear()
