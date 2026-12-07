"""Tests for Sarvam STT, Qwen->Gemini failover, offline embeddings/NB, and privacy/health."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.config import Settings, get_settings
from backend.app.db.models import GraphCheckpoint
from backend.app.db.session import get_session_factory, init_db
from backend.app.main import create_app
from backend.app.ml.sensitive_classifier import (
    clear_sensitive_classifier_cache,
    get_classifier_status,
    predict_sensitivity,
)
from backend.app.schemas.intake import IntakeExtractionOutput
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.embeddings import compute_embedding
from backend.app.services.intake_llm import (
    _build_provider_chain,
    run_structured_intake,
    transcribe_voice_complaint,
)
from scripts.seed_datasets import seed_database


class _DummyResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("POST", "https://example.invalid"),
                response=httpx.Response(self.status_code),
            )

    def json(self) -> Any:
        return self._payload


def test_qwen_primary_and_hallucinated_category_failover_to_gemini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "qwen_gem.db"
    cfg = Settings(
        database_url=f"sqlite:///{db_path.as_posix()}",
        local_data_dir=str(tmp_path),
        llm_provider="auto",
        qwen_api_key="fake-qwen-key",
        qwen_base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        qwen_model="qwen-plus",
        google_api_key="fake-gem-key",
    )
    assert cfg.active_llm_mode == "qwen"
    assert _build_provider_chain(cfg, "qwen") == [
        ("qwen", "qwen-plus"),
        ("gemini", cfg.gemini_model),
    ]

    init_db(cfg)
    factory = get_session_factory(cfg)
    qwen_kwargs: dict[str, Any] = {}
    gemini_kwargs: dict[str, Any] = {}
    qwen_category_to_return = "C001"

    class _FakeStructured:
        def __init__(self, category_id: str, tokens_key: str) -> None:
            self.category_id = category_id
            self.tokens_key = tokens_key

        def invoke(self, _msgs: Any) -> dict[str, Any]:
            usage = (
                {"input_tokens": 50, "output_tokens": 20}
                if self.tokens_key == "input_tokens"
                else {"prompt_tokens": 45, "completion_tokens": 25}
            )
            return {
                "parsed": IntakeExtractionOutput(
                    description="Large pothole on main road near Pathrad.",
                    category_id=self.category_id,
                    subcategory="Potholes",
                    taluka="Himayatnagar",
                    locality="Pathrad",
                    location="Pathrad, Himayatnagar",
                    urgency="HIGH",
                    sentiment="URGENT",
                    affected_scope="LOCALITY",
                    missing_information=[],
                    confidence=0.93,
                    concise_rationale="Matched pothole category.",
                ),
                "raw": type("RawMsg", (), {"usage_metadata": usage})(),
            }

    class _FakeChatOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            qwen_kwargs.update(kwargs)

        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _FakeStructured:
            return _FakeStructured(qwen_category_to_return, "prompt_tokens")

    class _FakeChatGemini:
        def __init__(self, **kwargs: Any) -> None:
            gemini_kwargs.update(kwargs)

        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _FakeStructured:
            return _FakeStructured("C001", "input_tokens")

    import langchain_google_genai
    import langchain_openai

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)
    monkeypatch.setattr(langchain_google_genai, "ChatGoogleGenerativeAI", _FakeChatGemini)
    qwen_breaker = get_circuit_breaker("qwen")
    gem_breaker = get_circuit_breaker("gemini")
    qwen_breaker.reset()
    gem_breaker.reset()

    with factory() as session:
        seed_database(session, settings=cfg)
        out, meta = run_structured_intake(
            session,
            complaint_text="Big pothole near Pathrad road.",
            settings=cfg,
        )
        assert qwen_kwargs["base_url"] == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
        assert qwen_kwargs["model"] == "qwen-plus"
        assert qwen_kwargs["max_retries"] == 0
        assert meta.llm_mode == "qwen"
        assert meta.prompt_tokens == 45
        assert meta.completion_tokens == 25
        assert out.category_id == "C001"

        # Hallucinated category_id from Qwen must fail over to Gemini (not short-circuit to mock)
        qwen_category_to_return = "C999"
        out2, meta2 = run_structured_intake(
            session,
            complaint_text="Big pothole near Pathrad road.",
            settings=cfg,
        )
        assert meta2.llm_mode == "gemini"
        assert out2.category_id == "C001"
        assert gemini_kwargs["max_retries"] == 0
        assert qwen_breaker.failure_count >= 1

    qwen_breaker.reset()
    gem_breaker.reset()


def test_sarvam_voice_stt_primary_and_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    audio_b64 = base64.b64encode(b"RIFFdemoaudio").decode("ascii")
    cfg = Settings(
        voice_stt_provider="auto",
        sarvam_api_key="fake-sarvam-key",
        sarvam_stt_model="saaras:v4",
        google_api_key="",
    )
    assert cfg.active_voice_mode == "sarvam_stt"

    seen_calls: list[dict[str, Any]] = []

    def _mock_post(url: str, **kwargs: Any) -> _DummyResponse:
        seen_calls.append({"url": url, **kwargs})
        return _DummyResponse(
            {
                "transcript": "पाथ्रड भागात रस्त्यावर मोठा खड्डा आहे.",
                "language_code": "mr-IN",
            }
        )

    get_circuit_breaker("sarvam_stt").reset()
    monkeypatch.setattr(httpx, "post", _mock_post)

    transcript, lang, mode = transcribe_voice_complaint(
        audio_base64=audio_b64,
        audio_filename="marathi_note.wav",
        language="mr",
        settings=cfg,
    )
    assert mode == "sarvam_stt"
    assert lang == "mr"
    assert "खड्डा" in transcript
    assert seen_calls[0]["url"] == "https://api.sarvam.ai/speech-to-text"
    assert seen_calls[0]["headers"]["api-subscription-key"] == "fake-sarvam-key"
    assert seen_calls[0]["data"]["model"] == "saaras:v4"
    assert seen_calls[0]["data"]["language_code"] == "mr-IN"

    # When Sarvam fails and Gemini Audio is unset, fails over cleanly to local mock
    def _fail_post(*_args: Any, **_kwargs: Any) -> _DummyResponse:
        raise RuntimeError("sarvam down")

    monkeypatch.setattr(httpx, "post", _fail_post)
    fb_text, fb_lang, fb_mode = transcribe_voice_complaint(
        audio_base64=audio_b64,
        audio_filename="marathi_note.wav",
        language="mr",
        settings=cfg,
    )
    assert fb_mode == "mock_voice_transcriber"
    assert fb_lang == "mr"
    assert len(fb_text) > 10
    get_circuit_breaker("sarvam_stt").reset()


def test_offline_embeddings_and_local_complement_nb_make_zero_network_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbid_network(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Offline embeddings and ComplementNB must not make HTTP calls")

    monkeypatch.setattr(httpx, "post", _forbid_network)
    clear_sensitive_classifier_cache()

    vec = compute_embedding("रस्त्यावर खड्डा आहे", dim=384)
    assert len(vec) == 384
    assert any(abs(v) > 0.0 for v in vec)

    pred = predict_sensitivity(
        "A woman is being followed and harassed near the market every evening."
    )
    assert pred.model_loaded is True
    assert pred.is_sensitive is True
    assert pred.model_name == "complement_nb"

    status = get_classifier_status()
    assert status["mode"] == "local_complement_nb"
    clear_sensitive_classifier_cache()


def test_stage1_ml_draft_redaction_trace_privacy_and_scoped_health_breakers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "privacy_health.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("VOICE_STT_PROVIDER", "mock")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    get_settings.cache_clear()
    clear_sensitive_classifier_cache()
    get_circuit_breaker("sarvam_stt").reset()
    get_circuit_breaker("qwen").reset()
    get_circuit_breaker("gemini").reset()

    try:
        with TestClient(create_app()) as client:
            # Stage 1 draft with ML-flagged text marks checkpoint sensitive=True immediately
            draft_resp = client.post(
                "/api/intake/draft",
                json={
                    "complaint_text": (
                        "A woman is being followed and harassed near the market every evening."
                    )
                },
            )
            assert draft_resp.status_code == 200
            draft = draft_resp.json()
            gid = draft["grievance_id"]

            assert draft["sensitive"] is True

            factory = get_session_factory(get_settings())
            with factory() as session:
                ckpts = session.scalars(select(GraphCheckpoint)).all()
                matched_states = [
                    c.state_json for c in ckpts if (c.state_json or {}).get("grievance_id") == gid
                ]
                assert matched_states
                assert any(st.get("sensitive") is True for st in matched_states)

            # officer_basic must NOT bypass trace redaction (allow_basic=False)
            basic_trace = client.get(
                f"/api/traces/{gid}",
                headers={"X-Demo-Role": "officer_basic"},
            )
            assert basic_trace.status_code == 200
            basic_data = basic_trace.json()
            assert basic_data["langfuse_url"] is None
            for sp in basic_data["spans"]:
                attrs = sp["attributes"]
                for hidden_key in (
                    "blocking_flags",
                    "ml_sensitive_flagged",
                    "ml_sensitive_probability",
                    "location",
                    "taluka",
                    "locality",
                    "category_suggestion",
                    "policy_reason",
                    "route",
                ):
                    assert hidden_key not in attrs

            # Full officer sees trace attributes
            officer_trace = client.get(
                f"/api/traces/{gid}",
                headers={"X-Demo-Role": "officer"},
            )
            assert officer_trace.status_code == 200
            assert any(
                "category_suggestion" in sp["attributes"]
                for sp in officer_trace.json()["spans"]
            )

            # Opening sarvam_stt breaker degrades voice_stt ONLY; llm_provider stays "ok"
            sarvam_breaker = get_circuit_breaker("sarvam_stt")
            for _ in range(3):
                sarvam_breaker.call(
                    lambda: (_ for _ in ()).throw(RuntimeError("stt down")),
                    fallback=lambda: "ok",
                )
            assert sarvam_breaker.state == "OPEN"

            hlt = client.get("/api/health").json()
            assert hlt["status"] == "ok"
            assert hlt["checks"]["llm_provider"]["status"] == "ok"
            assert "sarvam_stt" not in hlt["checks"]["llm_provider"]["providers"]
            assert hlt["checks"]["voice_stt"]["status"] == "degraded"
            assert hlt["checks"]["embeddings"]["mode"] == "local_deterministic_384"
            assert hlt["checks"]["sensitive_classifier"]["mode"] == "local_complement_nb"
    finally:
        get_circuit_breaker("sarvam_stt").reset()
        get_circuit_breaker("qwen").reset()
        get_circuit_breaker("gemini").reset()
        clear_sensitive_classifier_cache()
        get_settings.cache_clear()
