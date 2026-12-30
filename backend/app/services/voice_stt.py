"""Voice Speech-to-Text service (Sarvam AI primary -> Gemini audio -> deterministic fallback)."""

from __future__ import annotations

import base64
import binascii
import logging

from langchain_core.messages import HumanMessage

from backend.app.config import Settings, get_settings
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.intake_nlp import _extract_message_text, _redact_secrets, detect_language

logger = logging.getLogger(__name__)


def _sarvam_language_code(language: str) -> str:
    """Map short ISO language code to Sarvam BCP-47 code."""
    return {
        "mr": "mr-IN",
        "hi": "hi-IN",
        "en": "en-IN",
    }.get(language.strip().lower(), "unknown")


def transcribe_voice_complaint(
    *,
    audio_base64: str | None = None,
    audio_filename: str = "voice_note.wav",
    mime_type: str = "audio/wav",
    transcript_override: str | None = None,
    language: str = "en",
    settings: Settings | None = None,
) -> tuple[str, str, str]:
    """Transcribe voice audio into text for structured intake.

    Validates supplied base64 audio bytes and executes failover:
    Sarvam AI STT (primary) -> Gemini multimodal audio -> deterministic mock fallback.
    """
    cfg = settings or get_settings()
    clean_mime = (mime_type or "audio/wav").split(";")[0].strip().lower() or "audio/wav"
    raw_bytes = b""
    if audio_base64:
        try:
            raw_bytes = base64.b64decode(audio_base64.strip(), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("Invalid base64 audio payload.") from exc
        if not raw_bytes:
            raise ValueError("Uploaded voice payload is empty.")

    if transcript_override and transcript_override.strip():
        text = transcript_override.strip()
        return text, detect_language(text, language), "transcript_supplied"

    if not audio_base64:
        raise ValueError("Provide either audio_base64 or transcript_override for voice intake.")

    def _mock_transcribe() -> tuple[str, str, str]:
        lowered_name = audio_filename.lower()
        if "marathi" in lowered_name or language == "mr":
            text = "आमच्या वार्डात गटार तुंबले आहे आणि रस्त्यावर पाणी साचले आहे."
            return text, "mr", "mock_voice_transcriber"
        if "hindi" in lowered_name or language == "hi":
            text = "हमारे मोहल्ले में गड्ढा और गटार की समस्या है, कृपया तुरंत कार्रवाई करें।"
            return text, "hi", "mock_voice_transcriber"
        text = (
            "There is a damaged road pothole causing traffic safety issues "
            "for commuters in our locality."
        )
        return text, detect_language(text, language), "mock_voice_transcriber"

    voice_pref = cfg.voice_stt_provider.strip().lower()
    if voice_pref == "mock":
        return _mock_transcribe()

    if voice_pref in {"auto", "sarvam"} and cfg.sarvam_api_key.strip():

        def _sarvam_transcribe() -> tuple[str, str, str]:
            import httpx

            resp = httpx.post(
                cfg.sarvam_api_url.strip(),
                headers={"api-subscription-key": cfg.sarvam_api_key.strip()},
                files={"file": (audio_filename, raw_bytes, clean_mime)},
                data={
                    "model": cfg.sarvam_stt_model.strip() or "saaras:v4",
                    "mode": "transcribe",
                    "language_code": _sarvam_language_code(language),
                },
                timeout=20.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            transcript = str(payload.get("transcript") or "").strip()
            if len(transcript) < 3:
                return "", language, "sarvam_empty"
            raw_lang = str(payload.get("language_code") or "").strip().lower()
            inferred_lang = raw_lang.split("-")[0] if raw_lang else language
            detected = detect_language(
                transcript,
                inferred_lang if inferred_lang in {"en", "hi", "mr"} else language,
            )
            return transcript, detected, "sarvam_stt"

        try:
            sarvam_res = get_circuit_breaker("sarvam_stt").call(
                _sarvam_transcribe, fallback=None
            )
            if sarvam_res is not None:
                if sarvam_res[2] == "sarvam_empty":
                    raise ValueError(
                        "No clear speech detected in the recording. "
                        "Please speak clearly and try again."
                    )
                return sarvam_res
        except ValueError:
            raise
        except Exception as exc:
            logger.warning(
                "Sarvam STT failed/open, attempting fallback (%s)",
                _redact_secrets(str(exc), cfg),
            )

    if voice_pref in {"auto", "gemini", "sarvam"} and cfg.google_api_key.strip():

        def _gemini_transcribe() -> tuple[str, str, str]:
            from langchain_google_genai import ChatGoogleGenerativeAI

            llm = ChatGoogleGenerativeAI(
                model=cfg.gemini_model,
                google_api_key=cfg.google_api_key,
                temperature=0,
                timeout=15.0,
                max_retries=0,
            )
            msg = HumanMessage(
                content=[
                    {
                        "type": "text",
                        "text": (
                            "Transcribe this citizen civic grievance voice note accurately "
                            "in its original language (Marathi, Hindi, or English). "
                            "Return only the transcript text."
                        ),
                    },
                    {
                        "type": "media",
                        "mime_type": clean_mime,
                        "data": audio_base64.strip(),
                    },
                ]
            )
            response = llm.invoke([msg])
            transcript = _extract_message_text(response.content)
            if len(transcript) < 3:
                raise RuntimeError("Empty transcript returned by Gemini audio.")
            return transcript, detect_language(transcript, language), "gemini_audio"

        try:
            gemini_res = get_circuit_breaker("gemini_audio").call(
                _gemini_transcribe, fallback=None
            )
            if gemini_res is not None:
                return gemini_res
        except Exception as exc:
            logger.warning(
                "Gemini audio STT failed/open, falling back locally (%s)",
                _redact_secrets(str(exc), cfg),
            )

    return _mock_transcribe()
