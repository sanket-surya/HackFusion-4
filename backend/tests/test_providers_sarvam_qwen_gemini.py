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


def test_groq_qwen_only_intake_single_retry_and_failure_routes_to_human_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "groq_qwen.db"
    secret_key = "gsk_test_never_expose_secret_123456"  # noqa: S105
    cfg = Settings(
        database_url=f"sqlite:///{db_path.as_posix()}",
        local_data_dir=str(tmp_path),
        llm_provider="auto",
        qwen_api_key=secret_key,
        google_api_key="fake-gem-key",
    )
    assert cfg.active_llm_mode == "qwen"
    assert cfg.qwen_base_url == "https://api.groq.com/openai/v1"
    assert cfg.qwen_model == "qwen/qwen3.8-27b"
    assert _build_provider_chain(cfg, "qwen") == [
        ("qwen", "qwen/qwen3.8-27b"),
    ]

    init_db(cfg)
    factory = get_session_factory(cfg)
    qwen_kwargs: dict[str, Any] = {}
    gemini_called = False
    invoke_calls = 0
    qwen_category_to_return = "C001"

    class _FakeStructured:
        def invoke(self, _msgs: Any) -> dict[str, Any]:
            nonlocal invoke_calls
            invoke_calls += 1
            if qwen_category_to_return == "RAISE_SECRET":
                raise RuntimeError(f"Groq auth error with {secret_key}")
            return {
                "parsed": IntakeExtractionOutput(
                    description="Large pothole on main road near Pathrad.",
                    category_id=qwen_category_to_return,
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
                "raw": type(
                    "RawMsg", (), {"usage_metadata": {"prompt_tokens": 45, "completion_tokens": 25}}
                )(),
            }

    class _FakeChatOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            qwen_kwargs.update(kwargs)

        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _FakeStructured:
            return _FakeStructured()

    class _FakeChatGemini:
        def __init__(self, **_kwargs: Any) -> None:
            nonlocal gemini_called
            gemini_called = True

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
        assert qwen_kwargs["base_url"] == "https://api.groq.com/openai/v1"
        assert qwen_kwargs["model"] == "qwen/qwen3.8-27b"
        assert qwen_kwargs["max_retries"] == 0
        assert invoke_calls == 1
        assert meta.llm_mode == "qwen"
        assert meta.prompt_tokens == 45
        assert meta.completion_tokens == 25
        assert out.category_id == "C001"
        assert gemini_called is False

        # Failure (after at most 1 controlled retry) preserves complaint, masks API key in logs,
        # and does NOT fall over to Gemini or high-confidence auto-routing
        invoke_calls = 0
        qwen_category_to_return = "RAISE_SECRET"
        with caplog.at_level("WARNING"):
            out2, meta2 = run_structured_intake(
                session,
                complaint_text="Water pipe burst at Station Road Nanded.",
                settings=cfg,
            )
        assert invoke_calls == 2  # 1 initial + at most 1 controlled retry
        assert gemini_called is False
        assert meta2.llm_mode == "qwen_failure_human_review"
        assert out2.description == "Water pipe burst at Station Road Nanded."
        assert out2.category_id is None
        assert out2.confidence is None
        assert out2.missing_information
        assert secret_key not in caplog.text
        assert qwen_breaker.failure_count >= 1

    qwen_breaker.reset()
    gem_breaker.reset()


def test_groq_qwen_failure_in_langgraph_routes_to_human_review_and_blocks_work_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "groq_fail_workflow.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "auto")
    monkeypatch.setenv("QWEN_API_KEY", "gsk_fake_workflow_key_999")
    monkeypatch.setenv("QWEN_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setenv("QWEN_MODEL", "qwen/qwen3.8-27b")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    get_settings.cache_clear()

    class _FailingChatOpenAI:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> Any:
            return self

        def invoke(self, _msgs: Any) -> Any:
            raise TimeoutError("Groq request timed out")

    import langchain_openai

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FailingChatOpenAI)
    get_circuit_breaker("qwen").reset()

    try:
        with TestClient(create_app()) as client:
            draft_resp = client.post(
                "/api/intake/draft",
                json={
                    "complaint_text": "Streetlight poles are dark along Vazirabad Road in Nanded."
                },
            )
            assert draft_resp.status_code == 200
            draft = draft_resp.json()
            assert draft["description"] == (
                "Streetlight poles are dark along Vazirabad Road in Nanded."
            )
            assert draft["llm_mode"] == "qwen_failure_human_review"
            assert draft["confidence_level"] == "INVALID"
            assert draft["missing_information"]

            submit_resp = client.post(
                "/api/grievances",
                json={
                    "thread_id": draft["thread_id"],
                    "citizen_confirmed": True,
                },
            )
            assert submit_resp.status_code == 200
            submitted = submit_resp.json()
            assert submitted["status"] == "HUMAN_REVIEW_REQUIRED"
            assert submitted["policy_decision"] == "HUMAN_REVIEW_REQUIRED"
            assert submitted["human_review_required"] is True
            assert submitted["work_order_created"] is False
            assert (
                submitted["description"]
                == "Streetlight poles are dark along Vazirabad Road in Nanded."
            )
    finally:
        get_circuit_breaker("qwen").reset()
        get_settings.cache_clear()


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


def test_gemini_audio_failover_extracts_structured_content_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings(_env_file=None).gemini_model == "gemini-3.5-flash-lite"

    audio_b64 = base64.b64encode(b"RIFFdemoaudio").decode("ascii")
    cfg = Settings(
        _env_file=None,
        voice_stt_provider="auto",
        sarvam_api_key="fake-sarvam-key",
        google_api_key="fake-gem-key",
    )

    def _fail_post(*_args: Any, **_kwargs: Any) -> _DummyResponse:
        raise RuntimeError("sarvam down")

    responses: list[Any] = [
        [
            {"type": "thinking", "text": "internal thought"},
            {
                "type": "text",
                "text": "पाणी पुरवठा पाईपलाईन फुटली आहे.",
                "extras": {"signature": "sig123"},
            },
        ],
        [{"type": "text", "text": "", "extras": {"signature": "empty"}}],
    ]
    seen_models: list[str] = []

    class _FakeGeminiAudio:
        def __init__(self, **kwargs: Any) -> None:
            seen_models.append(str(kwargs.get("model")))

        def invoke(self, _msgs: Any) -> Any:
            payload = responses.pop(0)
            return type("Resp", (), {"content": payload})()

    import langchain_google_genai

    monkeypatch.setattr(httpx, "post", _fail_post)
    monkeypatch.setattr(langchain_google_genai, "ChatGoogleGenerativeAI", _FakeGeminiAudio)
    sarvam_breaker = get_circuit_breaker("sarvam_stt")
    gemini_breaker = get_circuit_breaker("gemini_audio")
    sarvam_breaker.reset()
    gemini_breaker.reset()

    try:
        transcript, lang, mode = transcribe_voice_complaint(
            audio_base64=audio_b64,
            audio_filename="water.wav",
            language="mr",
            settings=cfg,
        )
        assert seen_models == ["gemini-3.5-flash-lite"]
        assert mode == "gemini_audio"
        assert lang == "mr"
        assert transcript == "पाणी पुरवठा पाईपलाईन फुटली आहे."

        # Empty text inside structured blocks must not pass as a valid transcript
        fb_text, fb_lang, fb_mode = transcribe_voice_complaint(
            audio_base64=audio_b64,
            audio_filename="marathi_note.wav",
            language="mr",
            settings=cfg,
        )
        assert fb_mode == "mock_voice_transcriber"
        assert fb_lang == "mr"
        assert len(fb_text) > 10
    finally:
        sarvam_breaker.reset()
        gemini_breaker.reset()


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
