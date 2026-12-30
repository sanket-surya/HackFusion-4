"""Real-time translation endpoint, cache, fail-safe, and sensitive RBAC tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import create_app
from backend.app.services.cache import get_cache


def test_realtime_translation_cache_identity_and_rbac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "translate_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    get_cache().clear()

    app = create_app()
    with TestClient(app) as client:
        # 1. Identity translation skips unnecessary calls and preserves original verbatim
        same = client.post(
            "/api/translate",
            json={"text": "Pothole near market road", "target_language": "en"},
        )
        assert same.status_code == 200
        same_body = same.json()
        assert same_body["translation_mode"] == "identity"
        assert same_body["translated_text"] == "Pothole near market road"
        assert same_body["original_text"] == "Pothole near market road"

        # 2. Cross-language Marathi -> English computes, then serves second call from cache
        mr_text = "रस्त्यावर मोठा खड्डा आणि पाणी गळती आहे."
        first = client.post(
            "/api/translate",
            json={"text": mr_text, "source_language": "mr", "target_language": "en"},
        )
        assert first.status_code == 200
        first_body = first.json()
        assert first_body["original_text"] == mr_text
        assert first_body["cached"] is False
        assert "pothole" in first_body["translated_text"].lower()

        second = client.post(
            "/api/translate",
            json={"text": mr_text, "source_language": "mr", "target_language": "en"},
        )
        assert second.status_code == 200
        assert second.json()["cached"] is True

        # 3. Sensitive grievance translation blocked for public citizens, allowed for officer
        sens = client.post(
            "/api/grievances",
            json={
                "original_text": "Confidential harassment complaint at school.",
                "description": "Confidential harassment complaint",
                "category_id": "C017",
                "location": "Ward 1",
                "citizen_confirmed": True,
            },
        )
        assert sens.status_code == 200
        sens_gid = sens.json()["grievance_id"]

        cit_resp = client.post(
            "/api/translate",
            headers={"X-Demo-Role": "citizen"},
            json={
                "text": "Protected body",
                "target_language": "mr",
                "grievance_id": sens_gid,
            },
        )
        assert cit_resp.status_code == 403

        off_resp = client.post(
            "/api/translate",
            headers={"X-Demo-Role": "officer"},
            json={
                "text": "Confidential water and school safety complaint",
                "target_language": "mr",
                "grievance_id": sens_gid,
            },
        )
        assert off_resp.status_code == 200
        assert off_resp.json()["target_language"] == "mr"

    get_cache().clear()
    get_settings.cache_clear()
