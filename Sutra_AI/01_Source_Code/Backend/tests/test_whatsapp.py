"""Tests for Twilio WhatsApp outbound alerts, signature guard, and inbound complaint webhook."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.db.session import get_session_factory, init_db, system_rls_context
from backend.app.main import app
from backend.app.services.whatsapp import (
    format_whatsapp_alert,
    normalize_whatsapp_number,
    verify_twilio_signature,
)
from scripts.seed_datasets import seed_database


def test_normalize_whatsapp_number() -> None:
    assert normalize_whatsapp_number("+91 98765 43210") == "whatsapp:+919876543210"
    assert normalize_whatsapp_number("whatsapp:+919876543210") == "whatsapp:+919876543210"
    assert normalize_whatsapp_number("919876543210") == "whatsapp:+919876543210"
    try:
        normalize_whatsapp_number("abc")
        raise AssertionError("Expected ValueError for invalid phone")
    except ValueError:
        pass


def test_twilio_signature_verification() -> None:
    url = "https://example.com/api/webhooks/whatsapp"
    params = {"From": "whatsapp:+919876543210", "Body": "HELP"}
    signing_key = "unit-fixture-key"  # noqa: S105
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    valid_sig = base64.b64encode(
        hmac.new(signing_key.encode(), payload.encode(), hashlib.sha1).digest()
    ).decode()

    assert verify_twilio_signature(
        url=url, params=params, signature=valid_sig, auth_token=signing_key
    )
    assert not verify_twilio_signature(
        url=url, params=params, signature="bad-sig", auth_token=signing_key
    )
    assert not verify_twilio_signature(
        url=url,
        params={**params, "Body": "TAMPERED"},
        signature=valid_sig,
        auth_token=signing_key,
    )


def test_whatsapp_alert_templates_and_sensitive_redaction() -> None:
    en = format_whatsapp_alert(
        event_type="GRIEVANCE_SUBMITTED",
        grievance_id="GRV-DEMO-1",
        language="en",
        department="Public Works",
        status="OPEN",
        details={"category": "C001 — Road", "priority": "HIGH", "sla_due": "2027-01-05"},
    )
    assert "GRV-DEMO-1" in en
    assert "C001" in en
    assert "HIGH" in en

    sens = format_whatsapp_alert(
        event_type="GRIEVANCE_SUBMITTED",
        grievance_id="GRV-SENS-1",
        language="mr",
        is_sensitive=True,
        details={"category": "SECRET_CAT", "location": "PRIVATE_LOC"},
    )
    assert "GRV-SENS-1" in sens
    assert "SECRET_CAT" not in sens
    assert "PRIVATE_LOC" not in sens


def test_whatsapp_status_and_webhook_help_and_intake(monkeypatch, tmp_path: Path) -> None:
    db_file = tmp_path / "wa_test.db"
    cfg = Settings(
        database_url=f"sqlite:///{db_file.as_posix()}",
        llm_provider="mock",
        voice_stt_provider="mock",
        whatsapp_provider="console",
        whatsapp_verify_signature=False,
        langfuse_enabled=False,
    )
    init_db(cfg)
    factory = get_session_factory(cfg)
    with factory() as seed_db, system_rls_context(seed_db):
        seed_database(seed_db, settings=cfg)

    from backend.app.db.session import get_db

    def _override_db():
        with factory() as session:
            yield session

    monkeypatch.setattr("backend.app.api.routes.whatsapp.get_settings", lambda: cfg)
    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        st = client.get("/api/whatsapp/status")
        assert st.status_code == 200
        assert st.json()["provider"] == "console"
        assert st.json()["webhook_path"] == "/api/webhooks/whatsapp"

        r_help = client.post(
            "/api/webhooks/whatsapp",
            data={"From": "whatsapp:+919876543210", "Body": "HELP"},
        )
        assert r_help.status_code == 200
        assert "application/xml" in r_help.headers["content-type"]
        assert "<Response><Message>" in r_help.text
        assert "TRACK GRV-LIVE-XXXXXX" in r_help.text

        r_file = client.post(
            "/api/webhooks/whatsapp",
            data={
                "From": "whatsapp:+919876543210",
                "Body": "Large pothole on Station Road near Bus Stand causing traffic jams",
            },
        )
        assert r_file.status_code == 200
        m = re.search(r"(GRV-LIVE-[A-Z0-9]+)", r_file.text)
        assert m is not None
        gid = m.group(1)

        r_track = client.post(
            "/api/webhooks/whatsapp",
            data={"From": "whatsapp:+919876543210", "Body": f"TRACK {gid}"},
        )
        assert r_track.status_code == 200
        assert gid in r_track.text
        assert "Status:" in r_track.text

        r_sens = client.post(
            "/api/webhooks/whatsapp",
            data={
                "From": "whatsapp:+919876543210",
                "Body": "Confidential complaint about women harassment near railway station",
            },
        )
        assert r_sens.status_code == 200
        assert "confidential" in r_sens.text.lower()
        assert "Dept:" not in r_sens.text
    finally:
        app.dependency_overrides.pop(get_db, None)
