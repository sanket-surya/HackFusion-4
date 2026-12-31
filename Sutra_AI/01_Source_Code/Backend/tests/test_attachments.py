"""Multipart attachment lifecycle, security validation, and redaction tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import create_app
from backend.app.services.attachments import MAX_ATTACHMENT_BYTES

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01H\xaf\xa4q"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _configure_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db_name: str, **extra: str
) -> None:
    db_path = tmp_path / db_name
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    for k, v in extra.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


def _submit_grievance(
    client: TestClient,
    *,
    text: str,
    citizen_id: str = "demo-citizen",
    headers: dict[str, str] | None = None,
) -> dict[str, object]:
    hdrs = headers or {"X-Demo-Role": "citizen", "X-Demo-Actor": citizen_id}
    draft = client.post(
        "/api/intake/draft",
        json={
            "complaint_text": text,
            "language": "en",
            "taluka_hint": "Nanded",
            "locality_hint": "Vazirabad",
            "citizen_id": citizen_id,
        },
        headers=hdrs,
    )
    assert draft.status_code == 200
    body = draft.json()
    confirmed = client.post(
        "/api/grievances",
        json={
            "thread_id": body["thread_id"],
            "original_text": body["original_text"],
            "category_id": body["category_id"],
            "subcategory": body["subcategory"],
            "taluka": "Nanded",
            "locality": "Vazirabad",
            "urgency": body["urgency"],
            "citizen_confirmed": True,
            "citizen_id": citizen_id,
        },
        headers=hdrs,
    )
    assert confirmed.status_code == 200
    return confirmed.json()


def test_multipart_evidence_upload_list_download_and_validations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_env(tmp_path, monkeypatch, "att_valid.db")
    try:
        with TestClient(create_app()) as client:
            created = _submit_grievance(
                client,
                text="Burst drinking water pipe flooding Vazirabad main road.",
                citizen_id="demo-citizen",
            )
            gid = str(created["grievance_id"])
            citizen_hdrs = {"X-Demo-Role": "citizen", "X-Demo-Actor": "demo-citizen"}

            # 1. Valid PNG image upload persists binary and metadata
            up = client.post(
                f"/api/grievances/{gid}/attachments",
                files={"file": ("../../burst_pipe.png", _TINY_PNG, "image/png")},
                headers=citizen_hdrs,
            )
            assert up.status_code == 201
            att = up.json()
            assert att["filename"] == "burst_pipe.png"  # traversal stripped
            assert att["mime_type"] == "image/png"
            assert att["size_bytes"] == len(_TINY_PNG)
            assert att["redacted"] is False
            assert att["download_url"] == f"/api/grievances/{gid}/attachments/{att['id']}"

            # 2. List & download exact binary with safe headers
            listed = client.get(f"/api/grievances/{gid}/attachments", headers=citizen_hdrs)
            assert listed.status_code == 200
            assert len(listed.json()) == 1

            dl = client.get(str(att["download_url"]), headers=citizen_hdrs)
            assert dl.status_code == 200
            assert dl.content == _TINY_PNG
            assert dl.headers["content-type"].startswith("image/png")
            assert dl.headers["x-content-type-options"] == "nosniff"
            assert "attachment;" in dl.headers["content-disposition"]

            # 3. Third-party citizen cannot upload onto another citizen's grievance
            other = client.post(
                f"/api/grievances/{gid}/attachments",
                files={"file": ("note.txt", b"extra note", "text/plain")},
                headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "citizen-eve"},
            )
            assert other.status_code == 403

            # 4. Oversized file (> 5 MiB) rejected with 413
            oversized = client.post(
                f"/api/grievances/{gid}/attachments",
                files={"file": ("huge.txt", b"a" * (MAX_ATTACHMENT_BYTES + 1), "text/plain")},
                headers=citizen_hdrs,
            )
            assert oversized.status_code == 413

            # 5. Disallowed / disguised binary (MZ PE disguised as PNG & HTML script as TXT) -> 415
            disguised = client.post(
                f"/api/grievances/{gid}/attachments",
                files={"file": ("fake.png", b"MZ\x90\x00not-a-png", "image/png")},
                headers=citizen_hdrs,
            )
            assert disguised.status_code == 415

            xss_attempt = client.post(
                f"/api/grievances/{gid}/attachments",
                files={"file": ("evil.txt", b"<script>alert(1)</script>", "text/plain")},
                headers=citizen_hdrs,
            )
            assert xss_attempt.status_code == 415

            svg_attempt = client.post(
                f"/api/grievances/{gid}/attachments",
                files={"file": ("icon.svg", b"<svg onload=alert(1)/>", "image/svg+xml")},
                headers=citizen_hdrs,
            )
            assert svg_attempt.status_code == 415
    finally:
        get_settings.cache_clear()


def test_sensitive_attachment_redaction_and_jwt_owner_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signing_key = "test-jwt-key-for-attachment-min-32-chars"
    _configure_env(tmp_path, monkeypatch, "att_sens.db", JWT_SECRET=signing_key)
    try:
        with TestClient(create_app()) as client:
            token = jwt.encode(
                {
                    "sub": "cit-protected",
                    "role": "citizen",
                    "exp": datetime.now(UTC) + timedelta(minutes=30),
                },
                signing_key,
                algorithm="HS256",
            )
            owner_jwt_hdrs = {"Authorization": f"Bearer {token}"}

            created = _submit_grievance(
                client,
                text="Confidential harassment and extortion complaint against ward official.",
                citizen_id="cit-protected",
                headers=owner_jwt_hdrs,
            )
            gid = str(created["grievance_id"])
            assert created["sensitive"] is True

            # Owner uploads PDF evidence on sensitive grievance
            up = client.post(
                f"/api/grievances/{gid}/attachments",
                files={"file": ("evidence_doc.pdf", b"%PDF-1.4\n%test\n", "application/pdf")},
                headers=owner_jwt_hdrs,
            )
            assert up.status_code == 201
            att = up.json()
            assert att["redacted"] is True
            assert att["filename"] == "evidence_doc.pdf"

            # Unauthenticated / demo citizen viewer receives redacted metadata & 403 download
            pub_list = client.get(
                f"/api/grievances/{gid}/attachments",
                headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "cit-protected"},
            )
            assert pub_list.status_code == 200
            pub_att = pub_list.json()[0]
            assert pub_att["redacted"] is True
            assert pub_att["redacted_for_viewer"] is True
            assert pub_att["filename"] == "[REDACTED PROTECTED EVIDENCE]"
            assert pub_att["download_url"] is None

            pub_dl = client.get(
                f"/api/grievances/{gid}/attachments/{att['id']}",
                headers={"X-Demo-Role": "citizen", "X-Demo-Actor": "cit-protected"},
            )
            assert pub_dl.status_code == 403

            # JWT-verified owner and Officer can both inspect and download protected evidence
            own_dl = client.get(
                f"/api/grievances/{gid}/attachments/{att['id']}",
                headers=owner_jwt_hdrs,
            )
            assert own_dl.status_code == 200
            assert own_dl.content.startswith(b"%PDF-1.4")

            off_dl = client.get(
                f"/api/grievances/{gid}/attachments/{att['id']}",
                headers={"X-Demo-Role": "officer", "X-Demo-Actor": "off-1"},
            )
            assert off_dl.status_code == 200
            assert off_dl.content.startswith(b"%PDF-1.4")
    finally:
        get_settings.cache_clear()


def test_attachments_root_anchors_relative_dir_to_project_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.app.config import PROJECT_ROOT, Settings
    from backend.app.services.attachments import _attachments_root

    monkeypatch.chdir(tmp_path)
    cfg = Settings(local_data_dir="backend/local_data")
    expected = (PROJECT_ROOT / "backend" / "local_data" / "attachments").resolve()
    assert _attachments_root(cfg) == expected
