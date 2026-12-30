"""Phase 4 acceptance tests for the event-driven email notification system."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.config import Settings, get_settings
from backend.app.db.models import EmailNotification, Grievance
from backend.app.db.session import get_session_factory, init_db, system_rls_context
from backend.app.main import create_app
from backend.app.services.auth_service import create_user_account
from backend.app.services.email_notifications import (
    enqueue_email,
    notify_grievance_event,
    notify_user_registered,
    redact_error,
    render_email_template,
    reset_rate_limiter,
    retry_notification_by_id,
    validate_email_address,
)
from scripts.seed_datasets import seed_database


def _build_env(tmp_path: Path, **overrides: object) -> tuple[Settings, object, TestClient]:
    db_file = tmp_path / "email_phase4.db"
    cfg = Settings(
        database_url=f"sqlite:///{db_file.as_posix()}",
        app_env="production",
        demo_auth_enabled=False,
        jwt_secret="s" * 48,
        email_provider=str(overrides.get("email_provider", "console")),
        smtp_host=str(overrides.get("smtp_host", "")),
        smtp_password=str(overrides.get("smtp_password", "super-secret-pw")),
        email_max_retries=int(overrides.get("email_max_retries", 3)),
        email_rate_limit_per_minute=int(overrides.get("email_rate_limit_per_minute", 30)),
        llm_provider="mock",
        voice_stt_provider="mock",
        langfuse_enabled=False,
        intake_rate_limit_enabled=False,
    )
    get_settings.cache_clear()
    init_db(cfg)
    factory = get_session_factory(cfg)
    with factory() as s, system_rls_context(s):
        seed_database(s, settings=cfg)
        create_user_account(
            s,
            email="admin@sutra.test",
            full_name="Admin User",
            password="AdminPassword#1",  # noqa: S106
            role="admin",
        )
        create_user_account(
            s,
            email="officer.d001@sutra.test",
            full_name="Road Officer",
            password="OfficerPassword#1",  # noqa: S106
            role="officer",
            department_id="D001",
        )
        create_user_account(
            s,
            email="basic@sutra.test",
            full_name="Basic Officer",
            password="BasicPassword#1",  # noqa: S106
            role="officer_basic",
            department_id="D001",
        )
        create_user_account(
            s,
            email="citizen@sutra.test",
            full_name="Asha Citizen",
            password="CitizenPassword#1",  # noqa: S106
            role="citizen",
        )
        create_user_account(
            s,
            email="other.citizen@sutra.test",
            full_name="Other Citizen",
            password="OtherPassword#1",  # noqa: S106
            role="citizen",
        )

    app = create_app()
    client = TestClient(app)
    reset_rate_limiter()
    return cfg, factory, client


def test_email_validation_injection_redaction_and_multilingual_templates() -> None:
    """Validate recipient checks, CR/LF blocking, secret redaction, and en/hi/mr templates."""
    assert validate_email_address("  Citizen@Example.COM ") == "citizen@example.com"
    with pytest.raises(ValueError):
        validate_email_address("victim@example.com\r\nBcc: evil@example.com")
    with pytest.raises(ValueError):
        validate_email_address("not-an-email")

    redacted = redact_error("SMTP auth failed password=mysecret token=abc123")
    assert "mysecret" not in redacted
    assert "abc123" not in redacted
    assert "[REDACTED]" in redacted

    for lang in ("en", "hi", "mr"):
        subj, body = render_email_template(
            "GRIEVANCE_SUBMITTED",
            language=lang,
            grievance_id="GRV-TEST-001",
            department="PWD",
            status="CONFIRMED",
        )
        assert "GRV-TEST-001" in subj
        assert "GRV-TEST-001" in body

    # Sensitive template MUST omit complaint text/details
    s_subj, s_body = render_email_template(
        "GRIEVANCE_SUBMITTED",
        is_sensitive=True,
        grievance_id="GRV-SENS-001",
        department="Women Safety Secret",
    )
    assert "Confidential" in s_subj
    assert "Women Safety Secret" not in s_body


def test_email_lifecycle_idempotency_retry_disabled_and_sensitive_privacy(tmp_path: Path) -> None:
    """Cover registration, submission, assignment, status, resolve, retry, and privacy."""
    cfg, factory, _ = _build_env(tmp_path, email_provider="console", email_max_retries=3)

    # 1. Registration email + duplicate idempotency prevention
    r1 = notify_user_registered(
        "USR-REG-1", "newcitizen@sutra.test", "New Citizen", settings=cfg, sync=True
    )
    assert r1["delivery_status"] in {"SENT", "SKIPPED"}
    r2 = notify_user_registered(
        "USR-REG-1", "newcitizen@sutra.test", "New Citizen", settings=cfg, sync=True
    )
    assert r2["duplicate"] is True

    # Lookup seeded IDs
    with factory() as s:
        from backend.app.db.models import UserAccount

        cit = s.scalars(select(UserAccount).where(UserAccount.email == "citizen@sutra.test")).one()
        cit_id = cit.user_id

        # Create normal + sensitive grievances
        s.add(
            Grievance(
                grievance_id="GRV-EML-NORM",
                citizen_id=cit_id,
                original_text="Pothole on market road",
                language="en",
                description="Pothole on market road",
                category_id="C001",
                department_id="D001",
                department_assigned="Public Works Department",
                status="CONFIRMED",
                sensitive=False,
                identity_hiding=False,
            )
        )
        s.add(
            Grievance(
                grievance_id="GRV-EML-SENS",
                citizen_id=cit_id,
                original_text="PRIVATE_VICTIM_TEXT_DO_NOT_LEAK",
                language="en",
                description="PRIVATE_VICTIM_TEXT_DO_NOT_LEAK",
                category_id="C017",
                department_id="D001",
                department_assigned="Sensitive Unit",
                status="HUMAN_REVIEW_REQUIRED",
                sensitive=True,
                identity_hiding=True,
            )
        )
        s.commit()

    # 2–7. Submission, assignment, status, resolve, officer & admin alerts
    res_sub = notify_grievance_event(
        grievance_id="GRV-EML-NORM",
        citizen_event="GRIEVANCE_SUBMITTED",
        officer_event="OFFICER_ASSIGNED",
        admin_event="ADMIN_CRITICAL_ESCALATION",
        event_version="submit",
        session_factory=factory,
        settings=cfg,
        sync=True,
    )
    assert len(res_sub) >= 3
    assert all(x["delivery_status"] == "SENT" for x in res_sub)

    res_assign = notify_grievance_event(
        grievance_id="GRV-EML-NORM",
        citizen_event="DEPARTMENT_ASSIGNED",
        officer_event="OFFICER_REASSIGNED",
        event_version="assign1",
        session_factory=factory,
        settings=cfg,
        sync=True,
    )
    assert any(x["delivery_status"] == "SENT" for x in res_assign)

    res_resolve = notify_grievance_event(
        grievance_id="GRV-EML-NORM",
        citizen_event="GRIEVANCE_RESOLVED",
        event_version="resolve1",
        session_factory=factory,
        settings=cfg,
        sync=True,
    )
    assert res_resolve[0]["delivery_status"] == "SENT"

    # 8. Sensitive notification must NEVER go to officer_basic and never leak text
    res_sens = notify_grievance_event(
        grievance_id="GRV-EML-SENS",
        citizen_event="GRIEVANCE_SUBMITTED",
        officer_event="SENSITIVE_REVIEW_ALERT",
        admin_event="ADMIN_SENSITIVE_ALERT",
        event_version="sens1",
        session_factory=factory,
        settings=cfg,
        sync=True,
    )
    assert res_sens
    with factory() as s:
        sens_rows = s.scalars(
            select(EmailNotification).where(EmailNotification.grievance_id == "GRV-EML-SENS")
        ).all()
        assert sens_rows
        assert all(r.recipient_email != "basic@sutra.test" for r in sens_rows)
        assert all("PRIVATE_VICTIM_TEXT_DO_NOT_LEAK" not in r.subject for r in sens_rows)

    # 9. Invalid recipient rejected without crashing
    bad = enqueue_email(
        recipient_email="bad-email\r\nBcc:evil@x.com",
        event_type="STATUS_CHANGED",
        idempotency_key="bad-1",
        session_factory=factory,
        settings=cfg,
        sync=True,
    )
    assert bad["delivery_status"] == "FAILED"

    # 10. Provider disabled -> SKIPPED (never fakes SENT)
    disabled_cfg = cfg.model_copy(update={"email_provider": "disabled"})
    skipped = enqueue_email(
        recipient_email="citizen@sutra.test",
        event_type="STATUS_CHANGED",
        idempotency_key="disabled-1",
        session_factory=factory,
        settings=disabled_cfg,
        sync=True,
    )
    assert skipped["delivery_status"] == "SKIPPED"

    # 11. Transient failure retries and succeeds on attempt 2; persistent failure logs FAILED
    smtp_cfg = cfg.model_copy(update={"email_provider": "smtp", "smtp_host": "smtp.invalid"})
    calls = {"n": 0}

    def flaky_send(**_kwargs: object) -> tuple[str, str | None]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Transient SMTP timeout password=topsecret")
        return "SENT", None

    with patch(
        "backend.app.services.email_notifications.send_email_via_provider",
        side_effect=flaky_send,
    ):
        retried = enqueue_email(
            recipient_email="citizen@sutra.test",
            event_type="STATUS_CHANGED",
            idempotency_key="flaky-1",
            session_factory=factory,
            settings=smtp_cfg,
            sync=True,
        )
    assert retried["delivery_status"] == "SENT"
    assert retried["attempt_count"] == 2

    # Persistent failure + manual retry
    with patch(
        "backend.app.services.email_notifications.send_email_via_provider",
        side_effect=RuntimeError("SMTP down password=leakme"),
    ):
        failed = enqueue_email(
            recipient_email="citizen@sutra.test",
            event_type="STATUS_CHANGED",
            idempotency_key="fail-persist-1",
            session_factory=factory,
            settings=smtp_cfg,
            sync=True,
        )
    assert failed["delivery_status"] == "FAILED"
    assert failed["attempt_count"] == 3
    assert "leakme" not in (failed["last_error"] or "")

    with patch(
        "backend.app.services.email_notifications.send_email_via_provider",
        return_value=("SENT", None),
    ):
        after_retry = retry_notification_by_id(
            failed["id"], session_factory=factory, settings=smtp_cfg
        )
    assert after_retry["delivery_status"] == "SENT"

    # 13. Non-existent grievance (simulating rolled-back TX) creates zero email rows
    none_res = notify_grievance_event(
        grievance_id="GRV-DOES-NOT-EXIST",
        citizen_event="GRIEVANCE_SUBMITTED",
        session_factory=factory,
        settings=cfg,
        sync=True,
    )
    assert none_res == []


def test_email_api_preferences_and_role_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify /api/email-notifications RBAC, citizen scoping, and preference opt-out."""
    cfg, factory, _ = _build_env(tmp_path, email_provider="console")
    monkeypatch.setattr("backend.app.config.get_settings", lambda: cfg)
    monkeypatch.setattr("backend.app.api.routes.email_notifications.get_settings", lambda: cfg)
    monkeypatch.setattr("backend.app.api.routes.auth.get_settings", lambda: cfg)
    monkeypatch.setattr("backend.app.security.auth.get_settings", lambda: cfg)
    monkeypatch.setattr("backend.app.db.session.get_session_factory", lambda _s=None: factory)

    app = create_app()
    client = TestClient(app)

    def _tok(email: str, password: str) -> dict[str, str]:
        resp = client.post("/api/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 200
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    cit_h = _tok("citizen@sutra.test", "CitizenPassword#1")
    other_h = _tok("other.citizen@sutra.test", "OtherPassword#1")
    basic_h = _tok("basic@sutra.test", "BasicPassword#1")
    admin_h = _tok("admin@sutra.test", "AdminPassword#1")

    # Seed one email for citizen and one sensitive email for admin
    with factory() as s:
        from backend.app.db.models import UserAccount

        cit = s.scalars(select(UserAccount).where(UserAccount.email == "citizen@sutra.test")).one()
        cit_uid = cit.user_id

    enqueue_email(
        recipient_email="citizen@sutra.test",
        recipient_user_id=cit_uid,
        event_type="GRIEVANCE_SUBMITTED",
        idempotency_key="api-cit-1",
        grievance_id="GRV-API-1",
        session_factory=factory,
        settings=cfg,
        sync=True,
    )
    enqueue_email(
        recipient_email="admin@sutra.test",
        recipient_role="admin",
        event_type="ADMIN_SENSITIVE_ALERT",
        idempotency_key="api-sens-1",
        grievance_id="GRV-API-SENS",
        is_sensitive=True,
        session_factory=factory,
        settings=cfg,
        sync=True,
    )

    # Citizen sees own record only; other citizen sees none
    assert len(client.get("/api/email-notifications", headers=cit_h).json()) == 1
    assert len(client.get("/api/email-notifications", headers=other_h).json()) == 0
    # officer_basic must NOT see sensitive email record
    basic_rows = client.get("/api/email-notifications", headers=basic_h).json()
    assert all(not r["is_sensitive"] for r in basic_rows)
    # Admin sees status safely without secrets
    st = client.get("/api/email-notifications/status", headers=admin_h)
    assert st.status_code == 200
    assert "smtp_password" not in st.text
    assert client.get("/api/email-notifications/status", headers=cit_h).status_code == 403

    # Preference opt-out skips subsequent status email cleanly
    put = client.put(
        "/api/email-notifications/preferences",
        headers=cit_h,
        json={"status_updates": False, "language": "mr"},
    )
    assert put.status_code == 200
    assert put.json()["language"] == "mr"
    skipped_pref = enqueue_email(
        recipient_email="citizen@sutra.test",
        recipient_user_id=cit_uid,
        event_type="STATUS_CHANGED",
        idempotency_key="api-pref-optout-1",
        session_factory=factory,
        settings=cfg,
        sync=True,
    )
    assert skipped_pref["delivery_status"] == "SKIPPED"
