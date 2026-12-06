"""Tests for Sarvam STT, Qwen OpenAI-compatible LLM, E5 embeddings, and XLM-R+NB ensemble."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings, get_settings
from backend.app.db.session import get_session_factory, init_db
from backend.app.main import create_app
from backend.app.ml.sensitive_classifier import (
    clear_sensitive_classifier_cache,
    predict_sensitivity,
)
from backend.app.schemas.intake import IntakeExtractionOutput
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.embeddings import (
    clear_embedding_cache,
    compute_embedding,
    format_embedding_input,
)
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


def test_qwen_primary_chain_and_structured_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "qwen.db"
    cfg = Settings(
        database_url=f"sqlite:///{db_path.as_posix()}",
        local_data_dir=str(tmp_path),
        llm_provider="auto",
        qwen_api_key="fake-qwen-key",
        qwen_base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        qwen_model="qwen-plus",
        google_api_key="fake-gem-key",
        openai_api_key="fake-oai-key",
    )
    assert cfg.active_llm_mode == "qwen"
    assert _build_provider_chain(cfg, "qwen") == [
        ("qwen", "qwen-plus"),
        ("gemini", cfg.gemini_model),
        ("openai", cfg.openai_model),
    ]

    init_db(cfg)
    factory = get_session_factory(cfg)
    captured_kwargs: dict[str, Any] = {}

    class _FakeStructured:
        def invoke(self, _msgs: Any) -> dict[str, Any]:
            return {
                "parsed": IntakeExtractionOutput(
                    description="Large pothole on main road near Pathrad.",
                    category_id="C001",
                    subcategory="Potholes",
                    taluka="Himayatnagar",
                    locality="Pathrad",
                    location="Pathrad, Himayatnagar",
                    urgency="HIGH",
                    sentiment="URGENT",
                    affected_scope="LOCALITY",
                    missing_information=[],
                    confidence=0.93,
                    concise_rationale="Matched pothole category C001.",
                ),
                "raw": type("RawMsg", (), {"usage_metadata": {"input_tokens": 50}})(),
            }

    class _FakeChatOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.update(kwargs)

        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> _FakeStructured:
            return _FakeStructured()

    import langchain_openai

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)
    get_circuit_breaker("qwen").reset()

    with factory() as session:
        seed_database(session, settings=cfg)
        out, meta = run_structured_intake(
            session,
            complaint_text="Big pothole near Pathrad road.",
            settings=cfg,
        )

    assert captured_kwargs["base_url"] == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    assert captured_kwargs["model"] == "qwen-plus"
    assert meta.llm_mode == "qwen"
    assert out.category_id == "C001"


def test_sarvam_voice_stt_primary_and_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    audio_b64 = base64.b64encode(b"RIFFdemoaudio").decode("ascii")
    cfg = Settings(
        voice_stt_provider="auto",
        sarvam_api_key="fake-sarvam-key",
        sarvam_stt_model="saaras:v4",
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

    # When Sarvam raises an upstream error, fails over cleanly to deterministic mock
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


def test_multilingual_e5_prefix_hf_embeddings_and_hash_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_embedding_cache()
    assert (
        format_embedding_input(
            "Road pothole", model_name="intfloat/multilingual-e5-small", is_query=True
        )
        == "query: Road pothole"
    )
    assert (
        format_embedding_input(
            "Road pothole", model_name="intfloat/multilingual-e5-small", is_query=False
        )
        == "passage: Road pothole"
    )

    cfg = Settings(
        embedding_provider="hf",
        hf_api_token="fake-hf-token",  # noqa: S106
        embedding_model="intfloat/multilingual-e5-small",
        embedding_dim=384,
    )
    assert cfg.active_embedding_mode == "hf_inference"

    seen: list[dict[str, Any]] = []

    def _mock_hf_embed(url: str, **kwargs: Any) -> _DummyResponse:
        seen.append({"url": url, **kwargs})
        return _DummyResponse([0.5] * 384)

    get_circuit_breaker("embeddings").reset()
    monkeypatch.setattr(httpx, "post", _mock_hf_embed)

    vec = compute_embedding("रस्त्यावर खड्डा आहे", dim=384, is_query=True, settings=cfg)
    assert len(vec) == 384
    assert seen[0]["url"].endswith(
        "/models/intfloat/multilingual-e5-small/pipeline/feature-extraction"
    )
    assert seen[0]["json"]["inputs"].startswith("query: ")

    # Mismatched vector dimension cleanly falls back to deterministic 384-dim hash
    clear_embedding_cache()
    monkeypatch.setattr(httpx, "post", lambda *_a, **_kw: _DummyResponse([0.5] * 128))
    fb_vec = compute_embedding("रस्त्यावर खड्डा आहे", dim=384, is_query=False, settings=cfg)
    assert len(fb_vec) == 384
    get_circuit_breaker("embeddings").reset()
    clear_embedding_cache()


def test_transformer_plus_nb_sensitive_ensemble_and_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_sensitive_classifier_cache()
    cfg = Settings(
        hf_api_token="fake-hf-token",  # noqa: S106
        sensitive_transformer_enabled=True,
        sensitive_transformer_model="joeddav/xlm-roberta-large-xnli",
        sensitive_transformer_weight=0.60,
    )
    get_circuit_breaker("sensitive_transformer").reset()

    # Paraphrase with zero exact training keywords caught strongly by multilingual XLM-R NLI
    def _mock_hf_zs(_url: str, **_kwargs: Any) -> _DummyResponse:
        return _DummyResponse(
            {
                "labels": [
                    (
                        "sensitive personal safety, harassment, child protection, "
                        "electrical threat, or confidential medical concern"
                    ),
                    (
                        "routine civic infrastructure, water, sanitation, "
                        "road, or administrative request"
                    ),
                ],
                "scores": [0.96, 0.04],
            }
        )

    monkeypatch.setattr(httpx, "post", _mock_hf_zs)
    pred = predict_sensitivity("मला रोज संध्याकाळी रस्त्यावर त्रास दिला जातो.", settings=cfg)
    assert pred.model_loaded is True
    assert pred.is_sensitive is True
    assert pred.probability >= 0.45
    assert "joeddav/xlm-roberta-large-xnli+complement_nb" == pred.model_name

    # Check /api/health reports voice_stt, embeddings, and sensitive_classifier accurately
    db_path = tmp_path / "prov_health.db"
    with monkeypatch.context() as mp:
        mp.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
        mp.setenv("LOCAL_DATA_DIR", str(tmp_path))
        mp.setenv("SARVAM_API_KEY", "fake-sarvam")
        mp.setenv("QWEN_API_KEY", "fake-qwen")
        mp.setenv("HF_API_TOKEN", "fake-hf")
        # Keep TestClient startup seeding instant offline while testing active_embedding_mode via hf
        monkeypatch.setattr(httpx, "post", lambda *_a, **_kw: _DummyResponse([0.2] * 384))
        get_settings.cache_clear()
        clear_sensitive_classifier_cache()
        clear_embedding_cache()

        with TestClient(create_app()) as client:
            res = client.get("/api/health")
            assert res.status_code == 200
            checks = res.json()["checks"]
            assert checks["llm_provider"]["provider"] == "qwen"
            assert checks["voice_stt"]["provider"] == "sarvam_stt"
            assert checks["embeddings"]["provider"] == "hf_inference"
            assert checks["embeddings"]["model"] == "intfloat/multilingual-e5-small"
            assert checks["sensitive_classifier"]["transformer_ensemble"] == (
                "joeddav/xlm-roberta-large-xnli"
            )

    get_settings.cache_clear()
    clear_sensitive_classifier_cache()
    clear_embedding_cache()
    get_circuit_breaker("sensitive_transformer").reset()
    get_circuit_breaker("embeddings").reset()
