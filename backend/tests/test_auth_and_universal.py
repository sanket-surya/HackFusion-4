"""Acceptance tests: JWT Auth/RBAC/Revocation, Universal Dept/Category CRUD, and ML runtime."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.db.session import get_session_factory, init_db, system_rls_context
from backend.app.main import create_app
from backend.app.ml.model_loader import get_model_health
from backend.app.ml.sensitive_classifier import predict_sensitivity
from backend.app.services.auth_service import create_user_account


def _setup_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, demo_auth: bool = False
) -> tuple[TestClient, str]:
    db_path = tmp_path / "auth_univ.db"
    jwt_secret = "unit-test-secret-key-minimum-32-chars-long"  # noqa: S105
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("JWT_SECRET", jwt_secret)
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true" if demo_auth else "false")
    get_settings.cache_clear()
    settings = get_settings()
    init_db(settings)
    factory = get_session_factory(settings)
    with factory() as session, system_rls_context(session):
        create_user_account(
            session,
            email="admin@sutra.local",
            full_name="Test Admin",
            password="AdminPassword#1",  # noqa: S106
            role="admin",
        )
    app = create_app()
    return TestClient(app), jwt_secret


def _login(client: TestClient, email: str, password: str) -> dict[str, object]:
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_auth_login_rbac_revocation_and_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, jwt_secret = _setup_app(tmp_path, monkeypatch, demo_auth=False)
    with client:
        # 1. Demo headers MUST fail when DEMO_AUTH_ENABLED=false
        unauth = client.get("/api/grievances", headers={"X-Demo-Role": "admin"})
        assert unauth.status_code == 401

        # 2. Citizen self-registration (always role=citizen)
        reg = client.post(
            "/api/auth/register",
            json={
                "email": "citizen@sutra.local",
                "full_name": "Asha Citizen",
                "password": "CitizenPassword#1",
            },
        )
        assert reg.status_code == 201, reg.text
        cit_data = reg.json()
        assert cit_data["user"]["role"] == "citizen"
        cit_hdr = {"Authorization": f"Bearer {cit_data['access_token']}"}

        # 3. Wrong password returns generic 401
        bad = client.post(
            "/api/auth/login",
            json={"email": "citizen@sutra.local", "password": "WrongPassword"},
        )
        assert bad.status_code == 401

        # 4. Admin login & officer creation
        adm = _login(client, "admin@sutra.local", "AdminPassword#1")
        adm_hdr = {"Authorization": f"Bearer {adm['access_token']}"}
        assert adm["user"]["role"] == "admin"

        off_create = client.post(
            "/api/auth/officers",
            headers=adm_hdr,
            json={
                "email": "officer@sutra.local",
                "full_name": "Vikram Officer",
                "password": "OfficerPassword#1",
                "role": "officer",
                "department_id": "D001",
            },
        )
        assert off_create.status_code == 201, off_create.text
        off = _login(client, "officer@sutra.local", "OfficerPassword#1")
        off_hdr = {"Authorization": f"Bearer {off['access_token']}"}

        # 5. Role isolation checks
        assert client.get("/api/auth/users", headers=cit_hdr).status_code == 403
        assert client.get("/api/auth/users", headers=off_hdr).status_code == 403
        assert client.get("/api/auth/users", headers=adm_hdr).status_code == 200
        assert client.get("/api/auth/me", headers=off_hdr).json()["user"]["role"] == "officer"

        # 6. Logout revokes JWT JTI immediately
        assert client.post("/api/auth/logout", headers=cit_hdr).status_code == 200
        assert client.get("/api/auth/me", headers=cit_hdr).status_code == 401

        # 7. Expired token rejected with 401
        expired_tok = jwt.encode(
            {
                "sub": adm["user"]["user_id"],
                "user_role": "admin",
                "exp": int((datetime.now(UTC) - timedelta(minutes=5)).timestamp()),
            },
            jwt_secret,
            algorithm="HS256",
        )
        bad_exp = client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {expired_tok}"}
        )
        assert bad_exp.status_code == 401


def test_universal_department_category_and_supporting_assignment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _setup_app(tmp_path, monkeypatch, demo_auth=False)
    with client:
        adm = _login(client, "admin@sutra.local", "AdminPassword#1")
        adm_hdr = {"Authorization": f"Bearer {adm['access_token']}"}

        reg = client.post(
            "/api/auth/register",
            json={
                "email": "cit2@sutra.local",
                "full_name": "Rohan Citizen",
                "password": "CitizenPassword#2",
            },
        )
        cit_hdr = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # 1. Dynamically add a brand new department (no code changes)
        d_resp = client.post(
            "/api/departments",
            headers=adm_hdr,
            json={
                "department_id": "D901",
                "department_name": "Smart Solar Maintenance Cell",
                "service_scope": "Solar streetlights and smart poles",
            },
        )
        assert d_resp.status_code == 201, d_resp.text

        # Non-admin blocked
        assert (
            client.post(
                "/api/departments",
                headers=cit_hdr,
                json={
                    "department_id": "D902",
                    "department_name": "Blocked Dept",
                    "service_scope": "None",
                },
            ).status_code
            == 403
        )

        # 2. Dynamically add a brand new category (no restart needed)
        c_resp = client.post(
            "/api/categories",
            headers=adm_hdr,
            json={
                "category_id": "C901",
                "category": "Smart Infrastructure",
                "subcategory": "Solar Pole Battery Failure",
                "responsible_department_id": "D901",
                "sla_days": 3,
                "default_priority": "HIGH",
            },
        )
        assert c_resp.status_code == 201, c_resp.text
        assert any(c["category_id"] == "C901" for c in client.get("/api/categories").json())

        # 3. Unknown department rejected cleanly
        bad_cat = client.post(
            "/api/categories",
            headers=adm_hdr,
            json={
                "category_id": "C999",
                "category": "Bad",
                "subcategory": "Bad",
                "responsible_department_id": "D999",
            },
        )
        assert bad_cat.status_code == 400

        # 4. Authorize D002 as SUPPORTING for C901
        cap_resp = client.post(
            "/api/department-capabilities",
            headers=adm_hdr,
            json={
                "department_id": "D002",
                "category_id": "C901",
                "role_type": "SUPPORTING",
                "notes": "Joint trench inspection",
            },
        )
        assert cap_resp.status_code == 201, cap_resp.text

        # 5. Submit grievance assigned to C901 & attach supporting dept D002 (D003 blocked!)
        sub = client.post(
            "/api/grievances",
            headers=cit_hdr,
            json={
                "original_text": "Solar pole battery failed near Market road.",
                "category_id": "C901",
                "location": "Market road",
                "citizen_confirmed": True,
            },
        )
        assert sub.status_code == 200, sub.text
        gid = sub.json()["grievance_id"]

        ok_sup = client.post(
            f"/api/grievances/{gid}/supporting-departments",
            headers=adm_hdr,
            json={"department_id": "D002", "note": "Check pipe overlap"},
        )
        assert ok_sup.status_code == 201, ok_sup.text

        bad_sup = client.post(
            f"/api/grievances/{gid}/supporting-departments",
            headers=adm_hdr,
            json={"department_id": "D003", "note": "Unauthorized dept"},
        )
        assert bad_sup.status_code == 403

        # Reassignment records history
        reass = client.patch(
            f"/api/grievances/{gid}/assign",
            headers=adm_hdr,
            json={"department_id": "D901", "note": "Confirmed primary owner"},
        )
        assert reass.status_code == 200
        asgs = client.get(f"/api/grievances/{gid}/assignments", headers=adm_hdr)
        assert asgs.status_code == 200
        assert len(asgs.json()) >= 2


def test_ml_model_health_and_predictions() -> None:
    health = get_model_health(get_settings())
    assert health["status"] == "ok"
    assert health["loaded"] is True
    assert health["model_name"] == "complement_nb"
    assert health["sklearn_version"] == health["runtime_sklearn_version"]

    routine = predict_sensitivity("Pothole on main market road causing traffic.")
    sensitive = predict_sensitivity("Confidential report of harassment of a woman at night.")
    empty = predict_sensitivity("")
    assert routine.is_sensitive is False
    assert sensitive.is_sensitive is True
    assert empty.is_sensitive is False
