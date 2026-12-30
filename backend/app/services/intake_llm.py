"""Structured intake service using LangChain structured output with local fallback."""

from __future__ import annotations

import logging
import re

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import SecretStr
from sqlalchemy.orm import Session
from tenacity import retry, stop_after_attempt, wait_exponential

from backend.app.config import Settings, get_settings
from backend.app.schemas.intake import IntakeExtractionOutput
from backend.app.services.cache import get_cache
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.intake_nlp import (
    KEYWORD_HINTS,
    IntakeMetadata,
    _extract_location,
    _fallback_extract,
    _get_category_catalog,
    _known_locations,
    _preserved_failure_extract,
    _redact_secrets,
    _transliterate_to_english,
    detect_language,
    extract_location_components,
)
from backend.app.services.voice_stt import transcribe_voice_complaint

logger = logging.getLogger(__name__)

_INTAKE_PROMPT_TEMPLATE = (
    "You are a grievance intake extraction assistant. Extract a structured JSON draft "
    "using ONLY a category_id from the database list below. Never invent a category_id. "
    "Include sentiment (CALM/CONCERNED/DISTRESSED/URGENT) and affected_scope "
    "(INDIVIDUAL/LOCALITY/PUBLIC_HAZARD). Never reject or close a grievance. "
    "Return concise_rationale without chain-of-thought. "
    "Confidence must be between 0.0 and 1.0 representing classification confidence only."
)


def _get_intake_prompt(settings: Settings) -> str:
    """Fetch versioned intake prompt from Langfuse registry; cache local fallback for 5 min."""
    if settings.langfuse_configured:
        cache_key = f"intake:prompt:{settings.langfuse_host.strip()}"

        def _fetch() -> str:
            try:
                from backend.app.observability.langfuse_client import _get_shared_langfuse_client

                lf = _get_shared_langfuse_client(settings)
                prompt = lf.get_prompt(
                    "hackfusion-intake-v1",
                    fallback=_INTAKE_PROMPT_TEMPLATE,
                    max_retries=0,
                    fetch_timeout_seconds=2,
                )
                if prompt and prompt.prompt:
                    logger.debug(
                        "Loaded intake prompt from Langfuse registry (hackfusion-intake-v1)"
                    )
                    return str(prompt.prompt)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Langfuse prompt registry unavailable, using local fallback (%s)", exc)
            return _INTAKE_PROMPT_TEMPLATE

        return str(get_cache().get_or_compute(cache_key, ttl_seconds=300, compute=_fetch))
    return _INTAKE_PROMPT_TEMPLATE


def _build_provider_chain(cfg: Settings, primary_mode: str) -> list[tuple[str, str]]:
    """Build single-provider list (Groq Qwen 3.8 27B primary; optional explicit Gemini).

    General intake never chains across Alibaba, OpenRouter, OpenAI, or Gemini on Qwen
    failure; failed calls preserve the complaint and route to human review instead.
    """
    if primary_mode == "qwen":
        return [("qwen", cfg.qwen_model)]
    if primary_mode == "gemini":
        return [("gemini", cfg.gemini_model)]
    return []


def run_structured_intake(
    session: Session,
    *,
    complaint_text: str,
    language: str = "en",
    location_hint: str | None = None,
    taluka_hint: str | None = None,
    locality_hint: str | None = None,
    settings: Settings | None = None,
) -> tuple[IntakeExtractionOutput, IntakeMetadata]:
    """Extract structured draft bounded strictly to database category_master."""
    cfg = settings or get_settings()
    mode = cfg.active_llm_mode

    language = detect_language(complaint_text, language)
    classification_text = _transliterate_to_english(complaint_text, language)

    if mode in {"qwen", "gemini"}:
        categories = _get_category_catalog(session, settings=cfg)
        cat_catalog = "\n".join(
            f"- {c['category_id']}: {c['category']} / {c['subcategory']} "
            f"(default_priority={c['default_priority']})"
            for c in categories
        )
        base_prompt = _get_intake_prompt(cfg)
        schema_spec = (
            "Return ONLY a valid JSON object matching these exact keys:\n"
            '{"description": str, '
            '"category_id": "<exact category_id from Valid categories list below>", '
            '"subcategory": str|null, "taluka": str|null, "locality": str|null, '
            '"location": str|null, "urgency": "LOW"|"MEDIUM"|"HIGH"|"CRITICAL", '
            '"sentiment": "CALM"|"CONCERNED"|"DISTRESSED"|"URGENT", '
            '"affected_scope": "INDIVIDUAL"|"LOCALITY"|"PUBLIC_HAZARD", '
            '"missing_information": list[str], "confidence": float (0.0..1.0), '
            '"concise_rationale": str}.\n'
            "Leave missing_information as [] when complaint description and location are clear."
        )
        system_prompt = f"{base_prompt}\n\n{schema_spec}\n\nValid categories:\n{cat_catalog}"
        hint_line = (
            f"\nNormalized civic hints: {classification_text}"
            if classification_text != complaint_text
            else ""
        )
        user_prompt = (
            f"Language: {language}\n"
            f"Location hint: {location_hint or locality_hint or taluka_hint or 'None'}\n"
            f"Complaint: {complaint_text}{hint_line}"
        )
        providers = _build_provider_chain(cfg, mode)
        location_map = _known_locations(session, settings=cfg)
        valid_ids = {str(c["category_id"]) for c in categories}

        for provider_mode, provider_model in providers:
            breaker = get_circuit_breaker(provider_mode)

            @retry(
                stop=stop_after_attempt(2),
                wait=wait_exponential(multiplier=0.2, min=0.2, max=1.0),
                reraise=True,
            )
            def _call_single_provider(
                p_mode: str = provider_mode, p_model: str = provider_model
            ) -> tuple[IntakeExtractionOutput, IntakeMetadata]:
                llm: BaseChatModel
                if p_mode == "gemini":
                    from langchain_google_genai import ChatGoogleGenerativeAI

                    llm = ChatGoogleGenerativeAI(
                        model=p_model,
                        google_api_key=cfg.google_api_key,
                        temperature=0,
                        timeout=15.0,
                        max_retries=0,
                    )
                else:
                    from langchain_openai import ChatOpenAI

                    llm = ChatOpenAI(
                        model=p_model,
                        api_key=SecretStr(cfg.qwen_api_key),
                        base_url=cfg.qwen_base_url.strip() or None,
                        temperature=0,
                        request_timeout=15.0,
                        max_retries=0,
                    )

                structured = (
                    llm.with_structured_output(
                        IntakeExtractionOutput, method="json_mode", include_raw=True
                    )
                    if p_mode == "qwen"
                    else llm.with_structured_output(IntakeExtractionOutput, include_raw=True)
                )
                raw_resp = structured.invoke(
                    [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
                )
                parsed = raw_resp.get("parsed") if isinstance(raw_resp, dict) else raw_resp
                raw_msg = raw_resp.get("raw") if isinstance(raw_resp, dict) else None
                if not isinstance(parsed, IntakeExtractionOutput):
                    raise RuntimeError(f"{p_mode} returned invalid structured payload.")

                if not parsed.category_id or parsed.category_id not in valid_ids:
                    raise RuntimeError(
                        f"{p_mode} returned unknown category_id={parsed.category_id!r}."
                    )
                if "<think>" in (parsed.concise_rationale or "").lower():
                    parsed.concise_rationale = re.sub(
                        r"<think>.*?</think>",
                        "",
                        parsed.concise_rationale,
                        flags=re.IGNORECASE | re.DOTALL,
                    ).strip()[:300]
                if not (parsed.description or "").strip():
                    parsed.description = complaint_text.strip()[:2000]
                tal, loc, fmt = _extract_location(
                    classification_text,
                    location_map,
                    location_hint or parsed.location,
                    taluka_hint or parsed.taluka,
                    locality_hint or parsed.locality,
                )
                parsed.taluka = tal or parsed.taluka
                parsed.locality = loc or parsed.locality
                parsed.location = fmt or parsed.location

                usage = getattr(raw_msg, "usage_metadata", None) or {}
                est_prompt = max(80, len(system_prompt.split()) + len(user_prompt.split()))
                prompt_tokens = int(
                    usage.get("input_tokens") or usage.get("prompt_tokens") or est_prompt
                )
                completion_tokens = int(
                    usage.get("output_tokens") or usage.get("completion_tokens") or 85
                )
                total_tokens = int(
                    usage.get("total_tokens") or (prompt_tokens + completion_tokens)
                )
                return parsed, IntakeMetadata(
                    llm_mode=p_mode,
                    model_name=p_model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                )

            try:
                res = breaker.call(_call_single_provider, fallback=None)
                if res is not None:
                    return res
            except Exception as exc:
                logger.warning(
                    "LLM provider %s (%s) failed/open (%s)",
                    provider_mode,
                    provider_model,
                    _redact_secrets(str(exc), cfg),
                )

        failed_model = providers[0][1] if providers else cfg.qwen_model
        return _preserved_failure_extract(
            session,
            complaint_text=complaint_text,
            classification_text=classification_text,
            location_hint=location_hint,
            taluka_hint=taluka_hint,
            locality_hint=locality_hint,
            provider_mode=mode,
            model_name=failed_model,
            settings=cfg,
        )

    return _fallback_extract(
        session,
        complaint_text=complaint_text,
        classification_text=classification_text,
        location_hint=location_hint,
        taluka_hint=taluka_hint,
        locality_hint=locality_hint,
        settings=cfg,
    )


__all__ = [
    "KEYWORD_HINTS",
    "IntakeMetadata",
    "_build_provider_chain",
    "_redact_secrets",
    "_transliterate_to_english",
    "detect_language",
    "extract_location_components",
    "run_structured_intake",
    "transcribe_voice_complaint",
]
