"""Architecture hardening tests: surge detection, SLA monitor, rate limits, and module guards."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.db.models import (
    AuditLog,
    CategoryMaster,
    DepartmentDirectory,
    Grievance,
    GrievanceEmbedding,
)
from backend.app.db.session import get_session_factory, init_db
from backend.app.main import create_app
from backend.app.services.duplicates import detect_cluster_surge
from backend.app.services.embeddings import compute_embedding
from backend.app.services.sla_monitor import _run_sla_monitor_tick, get_monitor_status


def _configure_isolated_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_name: str,
    **extra_env: str,
) -> None:
    db_path = tmp_path / db_name
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    for key, value in extra_env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


def test_detect_cluster_surge_triggers_at_three_recent_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_isolated_env(tmp_path, monkeypatch, "surge.db")
    try:
        settings = get_settings()
        init_db(settings)
        factory = get_session_factory(settings)
        now = datetime.now(UTC)

        with factory() as session:
            for idx in range(3):
                summary = f"Overflowing storm water drain near Pathrad lane {idx + 1}."
                session.add(
                    GrievanceEmbedding(
                        id=f"EMB-SURGE-{idx}",
                        source_type="LIVE",
                        grievance_id=f"GRV-SURGE-{idx}",
                        category_id="C003",
                        taluka="Himayatnagar",
                        locality="Pathrad",
                        submission_date=(now - timedelta(days=idx + 1)).date(),
                        status="IN_PROGRESS",
                        sensitive=False,
                        redacted_summary=summary,
                        search_text=summary,
                        embedding=compute_embedding(summary, dim=settings.embedding_dim),
                    )
                )
            session.commit()

            surge, count = detect_cluster_surge(
                session,
                matches=[],
                category_id="C003",
                locality="Pathrad",
                submission_date=now,
            )
            assert surge is True
            assert count >= 3

            no_surge, low_count = detect_cluster_surge(
                session,
                matches=[],
                category_id="C003",
                locality="UnrelatedWard",
                submission_date=now,
            )
            assert no_surge is False
            assert low_count == 0
    finally:
        get_settings.cache_clear()


def test_sla_monitor_tick_escalates_overdue_grievance_and_writes_audit_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_isolated_env(tmp_path, monkeypatch, "sla_tick.db")
    try:
        settings = get_settings()
        init_db(settings)
        factory = get_session_factory(settings)
        overdue_submitted = datetime.now(UTC) - timedelta(days=10)

        with factory() as session:
            session.add(
                DepartmentDirectory(
                    department_id="D001",
                    department_name="Public Works Department (Roads)",
                    service_scope="Roads and potholes",
                    jurisdiction_type="Taluka",
                    jurisdiction_mapping="District-wide",
                    contact_email_demo="pwd-demo@example.invalid",
                    contact_channel="portal_demo",
                    mock_webhook_id="WH-D001",
                    is_real_contact=False,
                    notes="Synthetic test department",
                )
            )
            session.flush()
            session.add(
                CategoryMaster(
                    category_id="C001",
                    category="Roads & Infrastructure",
                    subcategory="Potholes",
                    responsible_department_id="D001",
                    responsible_department="Public Works Department (Roads)",
                    default_assignee="Junior Engineer",
                    sla_days=3,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="MEDIUM",
                    auto_resolution_allowed=True,
                    policy_note="Routine road maintenance",
                )
            )
            session.flush()
            session.add(
                Grievance(
                    grievance_id="GRV-OVERDUE-001",
                    citizen_id="cit-test",
                    original_text="Deep pothole on main road near Pathrad.",
                    language="en",
                    description="Deep pothole on main road near Pathrad.",
                    category_id="C001",
                    department_id="D001",
                    taluka="Himayatnagar",
                    locality="Pathrad",
                    sla_days=3,
                    submission_date=overdue_submitted,
                    due_date=overdue_submitted + timedelta(days=3),
                    sla_risk="ON_TRACK",
                    status="IN_PROGRESS",
                )
            )
            session.commit()

        _run_sla_monitor_tick(factory, settings)

        with factory() as session:
            refreshed = session.get(Grievance, "GRV-OVERDUE-001")
            assert refreshed is not None
            assert refreshed.sla_risk == "OVERDUE"

            audit_rows = list(
                session.query(AuditLog)
                .filter(
                    AuditLog.grievance_id == "GRV-OVERDUE-001",
                    AuditLog.action == "SLA_RISK_ESCALATION",
                )
                .all()
            )
            assert len(audit_rows) == 1
            assert audit_rows[0].actor_name == "sla-background-monitor"
            assert audit_rows[0].tool_result == "ESCALATED:ON_TRACK->OVERDUE"

        status = get_monitor_status()
        assert status["overdue_count"] >= 1
    finally:
        get_settings.cache_clear()


def test_intake_rate_limit_enforces_429_with_retry_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_isolated_env(
        tmp_path,
        monkeypatch,
        "rate_limit.db",
        INTAKE_RATE_LIMIT_ENABLED="true",
        INTAKE_RATE_LIMIT_PER_MINUTE="2",
    )
    try:
        app = create_app()
        payload = {"complaint_text": "Streetlight is broken near Pathrad bus stand."}
        with TestClient(app) as client:
            first = client.post("/api/intake/draft", json=payload)
            second = client.post("/api/intake/draft", json=payload)
            third = client.post("/api/intake/draft", json=payload)
            voice_blocked = client.post(
                "/api/intake/voice",
                json={"transcript_override": "Water tap has no supply since morning in Pathrad."},
            )
            health = client.get("/api/health")

        assert first.status_code == 200
        assert second.status_code == 200
        assert third.status_code == 429
        assert "Retry-After" in third.headers
        assert int(third.headers["Retry-After"]) >= 1
        assert voice_blocked.status_code == 429
        assert "Retry-After" in voice_blocked.headers
        assert health.status_code == 200
    finally:
        get_settings.cache_clear()


def test_architectural_guards_decoupled_routes_and_modular_graph_nodes() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    grievances_path = repo_root / "backend" / "app" / "api" / "routes" / "grievances.py"
    tree = ast.parse(grievances_path.read_text(encoding="utf-8"), filename=str(grievances_path))

    imported_modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.append(node.module)

    assert not any("routes.intake" in mod for mod in imported_modules), (
        f"grievances.py must not import from routes.intake; found {imported_modules}"
    )

    legacy_nodes_file = repo_root / "backend" / "app" / "graph" / "nodes.py"
    assert not legacy_nodes_file.exists(), (
        "Legacy monolithic backend/app/graph/nodes.py must be removed"
    )

    import backend.app.graph.nodes as nodes_pkg

    expected_exports = (
        "intake_node",
        "structured_validation_node",
        "citizen_confirmation_node",
        "policy_gate_node",
        "human_review_node",
        "retrieval_node",
        "duplicate_detection_node",
        "sla_prediction_node",
        "route_after_enrichment",
        "routing_node",
        "action_node",
        "persist_and_finalize_node",
    )
    for symbol in expected_exports:
        exported = getattr(nodes_pkg, symbol, None)
        assert callable(exported), f"backend.app.graph.nodes must export callable {symbol}"
