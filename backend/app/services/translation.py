"""Cached real-time multilingual translation service (English, Marathi, Hindi).

Translates citizen descriptions, summaries, and officer notes on demand across
English (en), Marathi (mr), and Hindi (hi) while ALWAYS preserving original_text
verbatim for auditability and legal accuracy.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import SecretStr

from backend.app.config import Settings, get_settings
from backend.app.services.cache import get_cache
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.intake_nlp import (
    _MR_HI_TO_EN,
    _extract_message_text,
    _redact_secrets,
    detect_language,
)

logger = logging.getLogger(__name__)

SUPPORTED_LANGUAGES = {"en", "mr", "hi"}
_SARVAM_TRANSLATE_URL = "https://api.sarvam.ai/translate"
_LANG_NAMES = {"en": "English", "mr": "Marathi", "hi": "Hindi"}
_BCP47 = {"en": "en-IN", "mr": "mr-IN", "hi": "hi-IN"}

_EN_TO_MR: dict[str, str] = {
    "pothole": "खड्डा",
    "road": "रस्ता",
    "water": "पाणी",
    "garbage": "कचरा",
    "drain": "गटार",
    "streetlight": "पथदिवा",
    "pipeline": "पाईपलाईन",
    "leakage": "गळती",
    "water supply": "पाणी पुरवठा",
    "contaminated water": "दूषित पाणी",
    "footpath": "पायवाट",
    "school": "शाळा",
    "bus stop": "बस स्थानक",
    "flooding": "पूर",
}

_EN_TO_HI: dict[str, str] = {
    "pothole": "गड्ढा",
    "road": "सड़क",
    "water": "पानी",
    "garbage": "कचरा",
    "drain": "नाला",
    "streetlight": "स्ट्रीटलाइट",
    "pipeline": "पाइपलाइन",
    "leakage": "रिसाव",
    "water supply": "जल आपूर्ति",
    "contaminated water": "दूषित पानी",
    "footpath": "फुटपाथ",
    "school": "स्कूल",
    "bus stop": "बस स्टॉप",
    "flooding": "जलभराव",
}

_DISCLAIMER = (
    "AI-translated convenience view. The original citizen or officer text is preserved "
    "verbatim and remains the authoritative record."
)


def _glossary_translate(text: str, source_lang: str, target_lang: str) -> str:
    """Deterministic keyword-level civic translation fallback when external APIs are offline."""
    english = text
    if source_lang in {"mr", "hi"}:
        for native, en in sorted(_MR_HI_TO_EN.items(), key=lambda kv: len(kv[0]), reverse=True):
            english = english.replace(native, en)
        if target_lang == "en":
            return english

    mapping = _EN_TO_MR if target_lang == "mr" else (_EN_TO_HI if target_lang == "hi" else {})
    if not mapping:
        return english
    out = english
    for en, localized in sorted(mapping.items(), key=lambda kv: len(kv[0]), reverse=True):
        out = out.replace(en, localized).replace(en.capitalize(), localized)
    return out


def _normalize_lang(code: str | None, *, default: str = "en") -> str:
    clean = (code or default).strip().lower().split("-")[0]
    return clean if clean in SUPPORTED_LANGUAGES else default


def translate_text(
    *,
    text: str,
    target_language: str,
    source_language: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Translate text cleanly into target_language (en|mr|hi) with TTL cache and fail-safe."""
    cfg = settings or get_settings()
    target = (target_language or "").strip().lower().split("-")[0]
    if target not in SUPPORTED_LANGUAGES:
        allowed = sorted(SUPPORTED_LANGUAGES)
        raise ValueError(
            f"Unsupported target_language '{target_language}'. Use one of {allowed}."
        )

    cleaned = text.strip()
    detected = (
        _normalize_lang(source_language)
        if source_language and source_language.strip()
        else _normalize_lang(detect_language(cleaned, "en"))
    )

    if not cleaned or detected == target:
        return {
            "original_text": text,
            "translated_text": text,
            "source_language": detected,
            "target_language": target,
            "translation_mode": "identity",
            "cached": False,
            "is_ai_translation": False,
            "disclaimer": _DISCLAIMER,
        }

    digest = hashlib.sha256(f"{detected}:{target}:{cleaned}".encode()).hexdigest()[:24]
    cache_key = f"translate:v1:{digest}"
    cache = get_cache()

    def _compute_uncached() -> dict[str, Any]:
        # 1. Sarvam AI formal Indian language translation when configured
        if cfg.llm_provider.strip().lower() != "mock" and cfg.sarvam_api_key.strip():

            def _call_sarvam() -> tuple[str, str]:
                import httpx

                resp = httpx.post(
                    _SARVAM_TRANSLATE_URL,
                    headers={"api-subscription-key": cfg.sarvam_api_key.strip()},
                    json={
                        "input": cleaned[:4000],
                        "source_language_code": _BCP47[detected],
                        "target_language_code": _BCP47[target],
                        "speaker_gender": "Female",
                        "mode": "formal",
                        "model": "mayura:v1",
                    },
                    timeout=12.0,
                )
                resp.raise_for_status()
                body = resp.json()
                translated = str(body.get("translated_text") or "").strip()
                if not translated:
                    raise RuntimeError("Empty translated_text from Sarvam translate.")
                return translated, "sarvam_translate"

            try:
                res = get_circuit_breaker("sarvam_translate").call(_call_sarvam, fallback=None)
                if res is not None:
                    return {
                        "translated_text": res[0],
                        "translation_mode": res[1],
                        "is_ai_translation": True,
                    }
            except Exception as exc:
                logger.warning("Sarvam translate failed (%s)", _redact_secrets(str(exc), cfg))

        # 2. Active LLM provider (Qwen / Gemini)
        llm_mode = cfg.active_llm_mode
        if llm_mode in {"qwen", "gemini"}:

            def _call_llm() -> tuple[str, str]:
                if llm_mode == "gemini":
                    from langchain_google_genai import ChatGoogleGenerativeAI

                    model: Any = ChatGoogleGenerativeAI(
                        model=cfg.gemini_model,
                        google_api_key=cfg.google_api_key,
                        temperature=0,
                        timeout=12.0,
                        max_retries=0,
                    )
                else:
                    from langchain_openai import ChatOpenAI

                    model = ChatOpenAI(
                        model=cfg.qwen_model,
                        api_key=SecretStr(cfg.qwen_api_key),
                        base_url=cfg.qwen_base_url.strip() or None,
                        temperature=0,
                        request_timeout=12.0,
                        max_retries=0,
                    )

                sys_prompt = (
                    f"Translate the civic grievance text faithfully from "
                    f"{_LANG_NAMES[detected]} to {_LANG_NAMES[target]}. "
                    "Preserve names, numbers, ward/locality names, and grievance IDs accurately. "
                    "Return ONLY the translated text with zero commentary."
                )
                msg = model.invoke(
                    [SystemMessage(content=sys_prompt), HumanMessage(content=cleaned)]
                )
                out = _extract_message_text(getattr(msg, "content", ""))
                if not out:
                    raise RuntimeError("Empty translation returned by LLM.")
                return out, f"{llm_mode}_translate"

            try:
                res = get_circuit_breaker(llm_mode).call(_call_llm, fallback=None)
                if res is not None:
                    return {
                        "translated_text": res[0],
                        "translation_mode": res[1],
                        "is_ai_translation": True,
                    }
            except Exception as exc:
                logger.warning("LLM translate failed (%s)", _redact_secrets(str(exc), cfg))

        # 3. Deterministic local glossary fallback (zero network / never breaks submission)
        return {
            "translated_text": _glossary_translate(cleaned, detected, target),
            "translation_mode": "local_glossary_fallback",
            "is_ai_translation": False,
        }

    cache = get_cache()
    computed_now = [False]

    def _compute_and_mark() -> dict[str, Any]:
        computed_now[0] = True
        return _compute_uncached()

    result = cache.get_or_compute(
        cache_key,
        ttl_seconds=86400,
        compute=_compute_and_mark,
        settings=cfg,
    )
    cached_hit = not computed_now[0]

    return {
        "original_text": text,
        "translated_text": str(result.get("translated_text") or text),
        "source_language": detected,
        "target_language": target,
        "translation_mode": str(result.get("translation_mode") or "local_glossary_fallback"),
        "cached": cached_hit,
        "is_ai_translation": bool(result.get("is_ai_translation", False)),
        "disclaimer": _DISCLAIMER,
    }
