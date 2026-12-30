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
        spa_officer = client.get("/officer", headers={"Accept": "text/html,application/xhtml+xml"})
        assert spa_officer.status_code in {200, 404}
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


def test_agent_trace_io_hierarchy_timing_and_sensitive_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "p_trace_io.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    monkeypatch.setenv("LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test-ci")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test-ci")
    get_settings.cache_clear()

    recorded_otel_calls: list[dict[str, object]] = []

    class _FakeObs:
        def __init__(self, entry: dict[str, object]) -> None:
            self._entry = entry

        def __enter__(self) -> _FakeObs:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def update(self, **kwargs: object) -> None:
            self._entry.setdefault("updates", []).append(kwargs)  # type: ignore[attr-defined]

    class _FakeLangfuseClient:
        def start_as_current_observation(self, **kwargs: object) -> _FakeObs:
            entry = dict(kwargs)
            recorded_otel_calls.append(entry)
            return _FakeObs(entry)

        def flush(self) -> None:
            return None

    from backend.app.observability import langfuse_client as lf_mod

    monkeypatch.setattr(lf_mod, "_get_shared_langfuse_client", lambda _cfg: _FakeLangfuseClient())

    with TestClient(create_app()) as client:
        # 1. Routine flow: every span records non-null input/output, Messages structure, and order
        draft = client.post(
            "/api/intake/draft",
            json={
                "complaint_text": (
                    "There is a large pothole on main road near Pathrad causing traffic delays."
                ),
                "taluka_hint": "Himayatnagar",
                "locality_hint": "Pathrad",
            },
        ).json()
        sub = client.post(
            "/api/grievances",
            json={"thread_id": draft["thread_id"], "citizen_confirmed": True},
        ).json()
        assert sub["status"] == "SIMULATED_WORK_ORDER_CREATED"

        tr = client.get(
            f"/api/traces/{sub['grievance_id']}", headers={"X-Demo-Role": "officer"}
        ).json()
        spans = tr["spans"]
        names = [sp["span_name"] for sp in spans]
        assert names.index("mock_work_order") < names.index("final_status")

        for sp in spans:
            assert sp["input"] is not None, f"{sp['span_name']} missing input"
            assert sp["output"] is not None, f"{sp['span_name']} missing output"
            assert sp["started_at"] != sp["ended_at"]
            assert sp["latency_ms"] > 0

        intake_sp = next(sp for sp in spans if sp["span_name"] == "intake_generation")
        assert isinstance(intake_sp["input"], list)
        assert intake_sp["input"][0]["role"] == "system"
        assert intake_sp["input"][1]["role"] == "user"
        assert "Pathrad" in intake_sp["input"][1]["content"]
        assert intake_sp["output"]["role"] == "assistant"
        assert intake_sp["output"]["content"]["category_id"] == "C001"

        # OTEL parent stages attached trace_context while child observations inherited context
        stage_calls = [
            c
            for c in recorded_otel_calls
            if c["name"] in {"stage_1_intake_pipeline", "stage_2_policy_execution_pipeline"}
        ]
        child_calls = [
            c
            for c in recorded_otel_calls
            if c["name"] in {"intake_generation", "policy_gate", "mock_work_order"}
        ]
        assert len(stage_calls) == 2
        assert all(c["trace_context"] is not None for c in stage_calls)
        assert all(c["trace_context"] is None for c in child_calls)
        assert any(
            u.get("output")  # type: ignore[attr-defined]
            for sc in stage_calls
            for u in sc.get("updates", [])  # type: ignore[attr-defined]
        )

        # 2. Sensitive flow: masks complaint/location in trace & redacts for basic view
        sens_draft = client.post(
            "/api/intake/draft",
            json={
                "complaint_text": (
                    "Confidential report: women-safety harassment concern at Main Chowk."
                )
            },
        ).json()
        sens_sub = client.post(
            "/api/grievances",
            json={"thread_id": sens_draft["thread_id"], "citizen_confirmed": True},
        ).json()

        off_trace = client.get(
            f"/api/traces/{sens_sub['grievance_id']}", headers={"X-Demo-Role": "officer"}
        ).json()
        off_intake = next(
            sp for sp in off_trace["spans"] if sp["span_name"] == "intake_generation"
        )
        assert "Main Chowk" not in str(off_intake["input"])
        assert "REDACTED SENSITIVE COMPLAINT" in str(off_intake["input"])

        basic_trace = client.get(
            f"/api/traces/{sens_sub['grievance_id']}", headers={"X-Demo-Role": "officer_basic"}
        ).json()
        assert basic_trace["langfuse_url"] is None
        for sp in basic_trace["spans"]:
            assert sp["input"] is None
            assert sp["output"] is None
    get_settings.cache_clear()


def test_hotspots_cache_scoped_and_review_dispute_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.app.services.cache import get_cache

    db_path = tmp_path / "p_bug_fixes.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    get_settings.cache_clear()
    cache = get_cache()
    cache.invalidate_prefix("hotspots:")
    seen_keys: list[str] = []
    orig_get_or_compute = cache.get_or_compute

    def _spy_get_or_compute(key: str, **kwargs: object) -> object:
        seen_keys.append(key)
        return orig_get_or_compute(key, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cache, "get_or_compute", _spy_get_or_compute)

    app = create_app()
    with TestClient(app) as client:
        # 1. Hotspots cache keys are isolated between citizen and officer scopes.
        res_cit = client.get(
            "/api/analytics/hotspots",
            headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-cache-1"},
        )
        assert res_cit.status_code == 200
        res_off = client.get(
            "/api/analytics/hotspots",
            headers={"X-Demo-Role": "officer", "X-Demo-Actor": "officer-cache-1"},
        )
        assert res_off.status_code == 200
        assert any(k.endswith(":citizen:citizen-cache-1") for k in seen_keys)
        assert any(k.endswith(":privileged") for k in seen_keys)

        # 2. Sensitive/low-confidence case enters review queue -> OVERRIDE clears review flag,
        # repeating action returns 409 Conflict, and citizen dispute resets pending state cleanly.
        draft = client.post(
            "/api/intake/draft",
            headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-rev-1"},
            json={
                "complaint_text": (
                    "Confidential report: bribery demand at taluka office in Nanded."
                ),
            },
        ).json()
        sub = client.post(
            "/api/grievances",
            headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-rev-1"},
            json={"thread_id": draft["thread_id"], "citizen_confirmed": True},
        ).json()
        gid = sub["grievance_id"]

        rq_items = client.get(
            "/api/review-queue?status=PENDING", headers={"X-Demo-Role": "officer"}
        ).json()
        item = next(it for it in rq_items if it["grievance_id"] == gid)

        ov_resp = client.post(
            f"/api/review-queue/{item['id']}/action",
            headers={"X-Demo-Role": "officer", "X-Demo-Actor": "officer-lead"},
            json={
                "action": "OVERRIDE",
                "decision_summary": "Overridden to Vigilance after supervisor triage.",
            },
        )
        assert ov_resp.status_code == 200
        assert ov_resp.json()["review_status"] == "OVERRIDDEN"
        assert ov_resp.json()["grievance_status"] == "OFFICER_OVERRIDDEN"

        g_after_ov = client.get(
            f"/api/grievances/{gid}", headers={"X-Demo-Role": "officer"}
        ).json()
        assert g_after_ov["human_review_required"] is False

        # Re-acting on a non-PENDING review item returns 409 Conflict.
        dup_act = client.post(
            f"/api/review-queue/{item['id']}/action",
            headers={"X-Demo-Role": "officer", "X-Demo-Actor": "officer-lead"},
            json={"action": "APPROVE", "decision_summary": "Duplicate approval attempt."},
        )
        assert dup_act.status_code == 409

        # Citizen disputes -> item returns to PENDING with HIGH priority and cleared stale metadata.
        disp = client.patch(
            f"/api/grievances/{gid}/status",
            headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-rev-1"},
            json={
                "status": "HUMAN_REVIEW_REQUIRED",
                "disputed": True,
                "note": "Need senior vigilance escalation.",
            },
        )
        assert disp.status_code == 200
        rq_reopened = client.get(
            f"/api/review-queue/{item['id']}", headers={"X-Demo-Role": "officer"}
        ).json()
        assert rq_reopened["review_status"] == "PENDING"
        assert rq_reopened["priority"] == "HIGH"
        assert rq_reopened["decision_summary"] is None
        assert rq_reopened["reviewed_by"] is None

        # 3. Thread hijack guard: Citizen B cannot resume Citizen A's interrupted draft.
        draft_a = client.post(
            "/api/intake/draft",
            headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-owner-a"},
            json={"complaint_text": "Pothole outside primary school in Loha."},
        ).json()
        hijack = client.post(
            "/api/grievances",
            headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-attacker-b"},
            json={"thread_id": draft_a["thread_id"], "citizen_confirmed": True},
        )
        assert hijack.status_code == 403

        # 4. ML guardrail checks edited description & protected status masks metadata.
        edited_sens = client.post(
            "/api/grievances",
            headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-owner-a"},
            json={
                "thread_id": draft_a["thread_id"],
                "description": (
                    "Confidential report: clerk demanded bribe and threatened women safety."
                ),
                "citizen_confirmed": True,
            },
        )
        assert edited_sens.status_code == 200
        edited_json = edited_sens.json()
        assert edited_json["sensitive"] is True
        assert edited_json["work_order_created"] is False
        assert edited_json["status"] == "HUMAN_REVIEW_REQUIRED"

        other_status = client.get(
            f"/api/intake/status/{edited_json['grievance_id']}",
            headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-other"},
        ).json()
        assert other_status["redacted_for_viewer"] is True
        assert other_status["category_id"] is None
        assert other_status["subcategory"] is None
        assert other_status["department_id"] is None
        assert other_status["department_assigned"] is None
        assert other_status["work_order_created"] is False
    get_settings.cache_clear()
