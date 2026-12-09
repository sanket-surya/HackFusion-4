"""Structured intake service using LangChain structured output with local fallback."""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session
from tenacity import retry, stop_after_attempt, wait_exponential

from backend.app.config import Settings, get_settings
from backend.app.db.models import CategoryMaster, GrievanceHistory
from backend.app.policy.confidence import evaluate_confidence
from backend.app.schemas.intake import IntakeExtractionOutput
from backend.app.services.cache import get_cache
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.embeddings import compute_embedding, cosine_similarity

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Langfuse Prompt Registry – versioned system prompt (fallback to constant)
# ---------------------------------------------------------------------------
_INTAKE_PROMPT_TEMPLATE = (
    "You are a grievance intake extraction assistant. Extract a structured JSON draft "
    "using ONLY a category_id from the database list below. Never invent a category_id. "
    "Include sentiment (CALM/CONCERNED/DISTRESSED/URGENT) and affected_scope "
    "(INDIVIDUAL/LOCALITY/PUBLIC_HAZARD). Never reject or close a grievance. "
    "Return concise_rationale without chain-of-thought. "
    "Confidence must be between 0.0 and 1.0 representing classification confidence only."
)


def _get_intake_prompt(settings: Settings) -> str:
    """Fetch versioned intake prompt from Langfuse registry; fallback to local constant."""
    if settings.langfuse_configured:
        try:
            from backend.app.observability.langfuse_client import _get_shared_langfuse_client

            lf = _get_shared_langfuse_client(settings)
            prompt = lf.get_prompt("hackfusion-intake-v1", fallback="")
            if prompt and prompt.prompt:
                logger.debug("Loaded intake prompt from Langfuse registry (hackfusion-intake-v1)")
                return prompt.prompt
        except Exception as exc:  # noqa: BLE001
            logger.debug("Langfuse prompt registry unavailable, using local fallback (%s)", exc)
    return _INTAKE_PROMPT_TEMPLATE


# ---------------------------------------------------------------------------
# Multilingual transliteration stub (Marathi/Hindi → English civic terms)
# ---------------------------------------------------------------------------
# In production: replace with Google Translate API or IndicTrans2 model.
# For demo/offline: deterministic mapping of common Devanagari civic terms.
_MR_HI_TO_EN: dict[str, str] = {
    "खड्डा": "pothole",
    "गड्ढा": "pothole",
    "रस्ता": "road",
    "पाणी": "water",
    "कचरा": "garbage",
    "गटार": "drain",
    "नाला": "drain",
    "नाली": "drain",
    "पथदिवा": "streetlight",
    "पाईपलाईन": "pipeline",
    "गळती": "leakage",
    "पाणी पुरवठा": "water supply",
    "दूषित पाणी": "contaminated water",
    "कचरा गाडी": "garbage vehicle",
    "पायवाट": "footpath",
    "फुटपाथ": "footpath",
    "वीज तार": "electric wire",
    "प्रमाणपत्र": "certificate",
    "सातबारा": "7/12 land record",
    "जमीन नोंद": "land record",
    "ग्रामपंचायत": "gram panchayat",
    "उद्यान": "public park",
    "महिला सुरक्षा": "women safety",
    "छेडछाड": "harassment",
    "बाल सुरक्षा": "child safety",
    "शाळा": "school",
    "बस स्थानक": "bus stop",
    "कृषी": "agriculture",
    "कालवा": "canal",
    "पशुवैद्यकीय": "veterinary",
    "रेशन": "ration",
    "पूर": "flooding",
}


def _transliterate_to_english(text: str, detected_lang: str) -> str:
    """Map Devanagari civic keywords to English equivalents before LLM/classifier.

    Multi-word phrases are replaced first (longest-match priority) so that
    "पाणी पुरवठा" → "water supply" before "पाणी" → "water" runs.
    """
    if detected_lang == "en":
        return text
    result = text
    # Sort by descending length so multi-word phrases match before single words
    for native, english in sorted(_MR_HI_TO_EN.items(), key=lambda kv: len(kv[0]), reverse=True):
        result = result.replace(native, english)
    return result

# Multilingual & domain cues mapped to category IDs (categories are still validated against DB)
KEYWORD_HINTS: dict[str, list[str]] = {
    "C001": [
        "pothole",
        "two-wheeler",
        "two wheeler",
        "road surface",
        "damaged road",
        "khadda",
        "rasta",
        "खड्डा",
        "रस्ता",
        "गड्ढा",
    ],
    "C002": ["footpath", "sidewalk", "pedestrian", "loose tiles", "पायवाट", "फुटपाथ"],
    "C003": ["pipeline", "water pipe", "leaking", "leakage", "galti", "गळती", "पाईपलाईन"],
    "C004": [
        "irregular water",
        "low water pressure",
        "water supply",
        "pani",
        "पाणी पुरवठा",
        "पाणी",
    ],
    "C005": ["unusual colour", "unusual smell", "water quality", "dirty water", "दूषित पाणी"],
    "C006": ["waste collection", "garbage vehicle", "missed waste", "कचरा गाडी"],
    "C007": ["open plot", "litter", "garbage", "dumping", "kachra", "कचरा"],
    "C008": [
        "drainage",
        "drain",
        "overflowing",
        "blocked drain",
        "stagnating",
        "gatar",
        "nala",
        "गटार",
        "नाला",
        "नाली",
    ],
    "C009": ["streetlight", "street light", "switched off", "dark lane", "पथदिवा"],
    "C010": [
        "exposed wire",
        "hanging wire",
        "electrical hazard",
        "electric cable",
        "live wire",
        "वीज तार",
    ],
    "C011": ["health centre", "clinic fan", "drinking-water facility"],
    "C012": ["public toilet", "unsafe public sanitation", "toilet cleaning"],
    "C013": ["certificate", "residence certificate", "record service", "प्रमाणपत्र"],
    "C014": ["land record", "plot record", "7/12", "सातबारा", "जमीन नोंद"],
    "C015": ["gram panchayat", "village-level", "ग्रामपंचायत"],
    "C016": ["public park", "garden", "park seating", "उद्यान"],
    "C017": ["women-safety", "women safety", "harassment", "mahila", "महिला सुरक्षा", "छेडछाड"],
    "C018": ["child-safety", "child safety", "child protection", "child-protection", "बाल सुरक्षा"],
    "C019": ["welfare scheme", "social welfare", "pension", "benefit application"],
    "C020": ["school", "classroom roof", "school washroom", "शाळा"],
    "C021": ["bus shelter", "bus stop", "public transport", "बस स्थानक"],
    "C022": ["agriculture extension", "farmers", "advisory session", "कृषी"],
    "C023": ["canal", "irrigation", "minor canal", "कालवा"],
    "C024": ["veterinary", "livestock", "animal", "पशुवैद्यकीय"],
    "C025": ["ration shop", "ration distribution", "pds", "रेशन"],
    "C026": ["public safety threat", "safety threat", "immediate threat", "assault threat"],
    "C027": ["flooding", "storm damage", "waterlogging", "heavy rain", "पूर"],
    "C028": ["wrong department", "misrouted"],
    "C029": ["repeatedly without", "repeated unresolved"],
    "C030": [
        "confidential medical",
        "medical-service access",
        "confidential concern about access to a public health",
    ],
}

MARATHI_OR_HINDI_RE = re.compile(r"[\u0900-\u097F]")
LOCATION_PATTERN = re.compile(
    r"\b(?:near|at|in|from|connected with)\s+([A-Z][A-Za-z]+(?:\s+Town|\s+Nagar)?)\b"
)


@dataclass
class IntakeMetadata:
    llm_mode: str
    model_name: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


def detect_language(text: str, requested: str = "en") -> str:
    """Detect Devanagari (mr/hi) or preserve supplied language tag."""
    if MARATHI_OR_HINDI_RE.search(text):
        return requested if requested in {"mr", "hi"} else "mr"
    return requested or "en"


def _db_cache_key(session: Session) -> str:
    """Derive a collision-free cache key per SQLAlchemy database URL."""
    bind = session.get_bind()
    raw_url = str(bind.url) if bind is not None else "default"
    return hashlib.sha256(raw_url.encode("utf-8")).hexdigest()[:16]


def _get_category_catalog(
    session: Session, *, settings: Settings | None = None
) -> list[dict[str, Any]]:
    """Load category_master rows for prompt & fallback classification (5-min TTL cache)."""
    cfg = settings or get_settings()
    db_key = _db_cache_key(session)
    cache_key = f"intake:categories:{db_key}"

    def _compute() -> list[dict[str, Any]]:
        categories = list(
            session.scalars(select(CategoryMaster).order_by(CategoryMaster.category_id)).all()
        )
        return [
            {
                "category_id": c.category_id,
                "category": c.category,
                "subcategory": c.subcategory,
                "default_priority": c.default_priority,
                "responsible_department": c.responsible_department,
                "sensitive": bool(c.sensitive),
                "identity_hiding": bool(c.identity_hiding),
            }
            for c in categories
        ]

    cached: list[dict[str, Any]] = get_cache().get_or_compute(
        cache_key, ttl_seconds=300, compute=_compute, settings=cfg
    )
    if not cached:
        fresh = _compute()
        if fresh:
            get_cache().invalidate_prefix(cache_key, settings=cfg)
            return list(
                get_cache().get_or_compute(
                    cache_key, ttl_seconds=300, compute=lambda: fresh, settings=cfg
                )
            )
    return list(cached)


def _known_locations(session: Session, *, settings: Settings | None = None) -> dict[str, str]:
    """Map lowercased locality -> taluka from seeded grievance_history (5-min TTL cache)."""
    cfg = settings or get_settings()
    db_key = _db_cache_key(session)
    cache_key = f"intake:locations:{db_key}"

    def _compute() -> dict[str, str]:
        rows = session.execute(
            select(
                GrievanceHistory.broad_location_locality, GrievanceHistory.broad_location_taluka
            ).distinct()
        ).all()
        mapping: dict[str, str] = {}
        for locality, taluka in rows:
            mapping[str(locality).strip().lower()] = str(taluka).strip()
            mapping[str(taluka).strip().lower()] = str(taluka).strip()
        return mapping

    cached: dict[str, str] = get_cache().get_or_compute(
        cache_key, ttl_seconds=300, compute=_compute, settings=cfg
    )
    if not cached:
        fresh = _compute()
        if fresh:
            get_cache().invalidate_prefix(cache_key, settings=cfg)
            return dict(
                get_cache().get_or_compute(
                    cache_key, ttl_seconds=300, compute=lambda: fresh, settings=cfg
                )
            )
    return dict(cached)


def _extract_location(
    text: str,
    location_map: dict[str, str],
    location_hint: str | None,
    taluka_hint: str | None,
    locality_hint: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Extract taluka, locality, and formatted location string."""
    if locality_hint or taluka_hint or location_hint:
        loc_key = (locality_hint or location_hint or "").strip().lower()
        tal = taluka_hint or location_map.get(loc_key)
        loc_name = locality_hint or location_hint
        formatted: str | None
        if loc_name and tal and loc_name != tal:
            formatted = f"{loc_name}, {tal}"
        else:
            formatted = loc_name or tal
        return tal, loc_name, formatted

    lowered = text.lower()
    # Prefer distinct locality names over taluka names (e.g. "Pathrad" before "Himayatnagar"),
    # then match longest phrase first (e.g. "Bhokar Town" before "Bhokar").
    ordered_keys = sorted(
        location_map.keys(),
        key=lambda k: (k != location_map[k].lower(), len(k)),
        reverse=True,
    )
    for loc_lower in ordered_keys:
        if re.search(rf"\b{re.escape(loc_lower)}\b", lowered):
            tal = location_map[loc_lower]
            display = loc_lower.title()
            if display.lower() == tal.lower():
                return tal, display, tal
            return tal, display, f"{display}, {tal}"

    match = LOCATION_PATTERN.search(text)
    if match:
        place = match.group(1).strip()
        tal = location_map.get(place.lower())
        return tal, place, f"{place}, {tal}" if tal else place

    return None, None, None


def extract_location_components(
    session: Session, location_text: str | None
) -> tuple[str | None, str | None, str | None]:
    """Re-extract taluka, locality, and formatted location from an edited location string."""
    if not (location_text or "").strip():
        return None, None, None
    location_map = _known_locations(session)
    return _extract_location(location_text or "", location_map, None, None, None)


def _detect_sentiment_and_scope(text: str, *, sensitive: bool) -> tuple[str, str]:
    """Infer citizen sentiment and affected population scope deterministically."""
    lowered = text.lower()
    if sensitive or any(
        w in lowered
        for w in (
            "harassment",
            "threat",
            "assault",
            "confidential",
            "exposed wire",
            "live wire",
            "flood",
            "mahila",
            "child",
        )
    ):
        sentiment = "DISTRESSED" if sensitive else "URGENT"
        scope = "PUBLIC_HAZARD" if not sensitive else "INDIVIDUAL"
        return sentiment, scope

    if any(
        w in lowered
        for w in (
            "two-wheeler",
            "two wheeler",
            "residents",
            "overflowing",
            "repeatedly",
            "again",
            "entire",
            "village",
            "ward",
            "school",
            "hospital",
            "bus",
            "market",
        )
    ):
        is_urgent = any(k in lowered for k in ("again", "flood", "urgent"))
        return ("URGENT" if is_urgent else "CONCERNED"), "LOCALITY"

    return "CONCERNED", "INDIVIDUAL"


_SECRET_PATTERN = re.compile(
    r"(?:gsk_[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+)"
)


def _redact_secrets(text: str, settings: Settings | None = None) -> str:
    """Scrub API keys and bearer tokens so secrets are never exposed or logged."""
    masked = _SECRET_PATTERN.sub("[REDACTED_SECRET]", str(text))
    if settings is not None:
        for secret in (
            settings.qwen_api_key.strip(),
            settings.google_api_key.strip(),
            settings.sarvam_api_key.strip(),
        ):
            if secret:
                masked = masked.replace(secret, "[REDACTED_SECRET]")
    return masked


def _preserved_failure_extract(
    session: Session,
    *,
    complaint_text: str,
    classification_text: str | None = None,
    location_hint: str | None,
    taluka_hint: str | None,
    locality_hint: str | None,
    provider_mode: str,
    model_name: str,
    settings: Settings | None = None,
) -> tuple[IntakeExtractionOutput, IntakeMetadata]:
    """Preserve original complaint and route to clarification/human review on LLM failure."""
    cfg = settings or get_settings()
    location_map = _known_locations(session, settings=cfg)
    match_text = classification_text or complaint_text
    taluka, locality, location = _extract_location(
        match_text, location_map, location_hint, taluka_hint, locality_hint
    )
    preserved = complaint_text.strip()
    if len(preserved) > 2000:
        preserved = preserved[:1997] + "..."
    missing = [
        f"clarification or manual category review ({provider_mode} model unavailable)"
    ]
    if not location:
        missing.append("location (taluka or locality)")
    sentiment, affected_scope = _detect_sentiment_and_scope(complaint_text, sensitive=False)
    output = IntakeExtractionOutput(
        description=preserved,
        category_id=None,
        subcategory=None,
        taluka=taluka,
        locality=locality,
        location=location,
        urgency="HIGH" if sentiment == "URGENT" else "MEDIUM",
        sentiment=sentiment,  # type: ignore[arg-type]
        affected_scope=affected_scope,  # type: ignore[arg-type]
        missing_information=missing,
        confidence=None,
        concise_rationale=(
            f"Preserved original complaint; {provider_mode} intake call failed after controlled "
            "retry and was routed to clarification or human review."
        ),
    )
    meta = IntakeMetadata(
        llm_mode=f"{provider_mode}_failure_human_review",
        model_name=model_name,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
    )
    return output, meta


def _fallback_extract(
    session: Session,
    *,
    complaint_text: str,
    classification_text: str | None = None,
    location_hint: str | None,
    taluka_hint: str | None,
    locality_hint: str | None,
    settings: Settings | None = None,
) -> tuple[IntakeExtractionOutput, IntakeMetadata]:
    """Deterministic local structured extractor constrained to DB category_master."""
    cfg = settings or get_settings()
    categories = _get_category_catalog(session, settings=cfg)
    location_map = _known_locations(session, settings=cfg)
    match_text = classification_text or complaint_text
    taluka, locality, location = _extract_location(
        match_text, location_map, location_hint, taluka_hint, locality_hint
    )

    lowered = match_text.lower()
    query_vec = compute_embedding(match_text)

    scored: list[tuple[float, dict[str, Any], int]] = []
    for cat in categories:
        cat_id = str(cat["category_id"])
        cat_text = f"{cat['category']} {cat['subcategory']} {cat['responsible_department']}"
        sim = cosine_similarity(query_vec, compute_embedding(cat_text))
        hits = 0
        for cue in KEYWORD_HINTS.get(cat_id, []):
            if cue in lowered:
                hits += 1
        # Boost keyword cues strongly while keeping scores inside [0.0, 0.96]
        score = sim * 0.55 + min(hits, 2) * 0.28
        # Specific disambiguation: "drainage ... happened again" should still match C008 cleanly
        # unless the text explicitly says "repeatedly without a lasting fix" / "wrong department".
        if cat_id == "C008" and any(k in lowered for k in ("drain", "गटार", "नाली")):
            score += 0.25
        if cat_id == "C001" and any(k in lowered for k in ("pothole", "खड्डा", "गड्ढा")):
            score += 0.25
        if cat_id == "C017" and any(
            k in lowered for k in ("women", "harassment", "महिला")
        ):
            score += 0.30
        scored.append((score, cat, hits))

    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_cat, best_hits = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    margin = max(0.0, best_score - second_score)
    best_sensitive = bool(best_cat["sensitive"]) or bool(best_cat["identity_hiding"])

    missing: list[str] = []
    if len(complaint_text.strip()) < 15:
        missing.append("detailed complaint description")
    if not location:
        if best_sensitive:
            missing.append("preferred safe callback channel or broad area (optional)")
        else:
            missing.append("location (taluka or locality)")

    # Calibrated confidence score
    if best_hits == 0 and best_score < 0.22:
        raw_conf = 0.52
    elif not location and not best_sensitive:
        raw_conf = min(0.79, 0.68 + margin * 0.5)
    else:
        raw_conf = min(0.95, 0.78 + min(best_hits, 2) * 0.06 + min(margin, 0.2) * 0.35)

    # Ensure well-formed routine/sensitive/duplicate phrases stay decisively HIGH (>=0.88)
    if best_hits >= 1 and (location or best_sensitive):
        raw_conf = max(raw_conf, 0.89)

    confidence, _ = evaluate_confidence(raw_conf)
    clean_desc = complaint_text.strip()
    if len(clean_desc) > 220:
        clean_desc = clean_desc[:217] + "..."

    rationale = (
        f"Matched DB category {best_cat['category_id']} ({best_cat['subcategory']}) via local "
        f"structured classifier; location={'found' if location else 'missing'}."
    )
    sentiment, affected_scope = _detect_sentiment_and_scope(
        complaint_text, sensitive=best_sensitive
    )
    output = IntakeExtractionOutput(
        description=clean_desc,
        category_id=str(best_cat["category_id"]),
        subcategory=str(best_cat["subcategory"]),
        taluka=taluka,
        locality=locality,
        location=location,
        urgency=str(best_cat["default_priority"]),  # type: ignore[arg-type]
        sentiment=sentiment,  # type: ignore[arg-type]
        affected_scope=affected_scope,  # type: ignore[arg-type]
        missing_information=missing,
        confidence=confidence,
        concise_rationale=rationale,
    )
    meta = IntakeMetadata(
        llm_mode="mock_local_structured",
        model_name="local-deterministic-intake-v1",
        prompt_tokens=max(12, len(complaint_text.split()) * 2),
        completion_tokens=48,
        total_tokens=max(60, len(complaint_text.split()) * 2 + 48),
    )
    return output, meta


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

    # Keep citizen's raw text clean for description; transliterate a copy for classification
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
            'Return ONLY a valid JSON object matching these exact keys:\n'
            '{"description": str, "category_id": "C001".."C030", '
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

        # Real LLM failure must preserve complaint and route to clarification/human review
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


def _extract_message_text(content: Any) -> str:
    """Extract plain text from string or structured LangChain message blocks."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                if block.strip():
                    parts.append(block.strip())
            elif isinstance(block, dict):
                block_type = str(block.get("type") or "").lower()
                if block_type in {"thinking", "reasoning"}:
                    continue
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        return " ".join(parts).strip()
    return str(content).strip() if content is not None else ""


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
                raise RuntimeError("Empty transcript returned by Sarvam STT.")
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
                return sarvam_res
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


def _build_provider_chain(
    cfg: Settings, primary_mode: str
) -> list[tuple[str, str]]:
    """Build single-provider list (Groq Qwen 3.8 27B primary; optional explicit Gemini).

    General intake never chains across Alibaba, OpenRouter, OpenAI, or Gemini on Qwen
    failure; failed calls preserve the complaint and route to human review instead.
    """
    if primary_mode == "qwen":
        return [("qwen", cfg.qwen_model)]
    if primary_mode == "gemini":
        return [("gemini", cfg.gemini_model)]
    return []
