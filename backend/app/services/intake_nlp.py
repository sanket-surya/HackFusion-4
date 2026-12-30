"""Multilingual NLP helpers, location parsing, secret redaction, and deterministic fallback."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import CategoryMaster, GrievanceHistory
from backend.app.policy.confidence import evaluate_confidence
from backend.app.schemas.intake import IntakeExtractionOutput
from backend.app.services.cache import get_cache
from backend.app.services.embeddings import compute_embedding, cosine_similarity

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
_SECRET_PATTERN = re.compile(
    r"(?:gsk_[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+)"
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


def _transliterate_to_english(text: str, detected_lang: str) -> str:
    """Map Devanagari civic keywords to English equivalents before LLM/classifier."""
    if detected_lang == "en":
        return text
    result = text
    for native, english in sorted(_MR_HI_TO_EN.items(), key=lambda kv: len(kv[0]), reverse=True):
        result = result.replace(native, english)
    return result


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
            session.scalars(
                select(CategoryMaster)
                .where(CategoryMaster.is_active.is_(True))
                .order_by(CategoryMaster.category_id)
            ).all()
        )
        return [
            {
                "category_id": c.category_id,
                "category": c.category,
                "subcategory": c.subcategory,
                "default_priority": c.default_priority,
                "responsible_department": c.responsible_department,
                "responsible_department_id": c.responsible_department_id,
                "policy_note": c.policy_note,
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
    missing = [f"clarification or manual category review ({provider_mode} model unavailable)"]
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
    stop_words = {
        "the",
        "and",
        "for",
        "with",
        "near",
        "from",
        "there",
        "this",
        "that",
        "need",
        "needs",
        "help",
        "issue",
        "civic",
        "problem",
        "complaint",
    }
    query_tokens = {
        tok
        for tok in re.findall(r"[\w/\u0900-\u097F]+", lowered)
        if len(tok) >= 3 and tok not in stop_words
    }
    for cat in categories:
        cat_id = str(cat["category_id"])
        sub_l = str(cat["subcategory"]).lower()
        cat_text = (
            f"{cat['category']} {cat['subcategory']} "
            f"{cat['responsible_department']} {cat.get('policy_note', '')}"
        )
        sim = cosine_similarity(query_vec, compute_embedding(cat_text))
        hits = 0
        for cue in KEYWORD_HINTS.get(cat_id, []):
            if cue in lowered:
                hits += 1
        # Dynamic DB-driven matching for newly registered categories (no code changes needed)
        dyn_tokens = {
            tok
            for tok in re.findall(r"[\w/\u0900-\u097F]+", f"{cat['category']} {sub_l}".lower())
            if len(tok) >= 3 and tok not in (stop_words | {"other", "service", "services"})
        }
        token_hits = len(query_tokens & dyn_tokens)
        if sub_l and sub_l in lowered:
            token_hits += 2
        score = sim * 0.50 + min(hits, 2) * 0.28 + min(token_hits, 3) * 0.18
        # Only boost confidence floor for curated keyword hits or strong dynamic phrase hits
        conf_hits = hits if hits > 0 else (token_hits if token_hits >= 2 else 0)
        scored.append((score, cat, conf_hits))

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

    if best_hits == 0 and best_score < 0.22:
        raw_conf = 0.52
    elif not location and not best_sensitive:
        raw_conf = min(0.79, 0.68 + margin * 0.5)
    else:
        raw_conf = min(0.95, 0.78 + min(best_hits, 2) * 0.06 + min(margin, 0.2) * 0.35)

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
