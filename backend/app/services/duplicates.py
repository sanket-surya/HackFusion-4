"""Non-destructive duplicate detection and scoring engine."""

from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import GrievanceEmbedding
from backend.app.services.embeddings import (
    compute_embedding,
    cosine_similarity,
    expand_and_normalize,
)

logger = logging.getLogger(__name__)
TOKEN_RE = re.compile(r"[\w\u0900-\u097F]+", re.UNICODE)

# Minimum prefix length for stem-like matching (e.g. "drain" matches "drainage")
_STEM_LEN = 5


def _tokenize(text: str) -> set[str]:
    """Return expanded token set including 5-char prefix stems for English/Marathi matching."""
    expanded = expand_and_normalize(text)
    tokens = {t for t in TOKEN_RE.findall(expanded) if len(t) > 2}
    stems = {t[:_STEM_LEN] for t in tokens if len(t) >= _STEM_LEN}
    return tokens | stems


def compute_text_similarity(
    text_a: str, text_b: str, vec_a: list[float], vec_b: list[float]
) -> float:
    """Combine normalized vector cosine similarity and lexical overlap into [0.0, 1.0]."""
    vec_sim = cosine_similarity(vec_a, vec_b)
    tok_a = _tokenize(text_a)
    tok_b = _tokenize(text_b)
    if tok_a and tok_b:
        jaccard = len(tok_a & tok_b) / len(tok_a | tok_b)
        overlap_a = len(tok_a & tok_b) / len(tok_a)
        lexical = 0.5 * jaccard + 0.5 * overlap_a
    else:
        lexical = 0.0
    combined = 0.55 * vec_sim + 0.45 * lexical
    return round(max(0.0, min(1.0, combined)), 4)


def compute_location_similarity(
    taluka_a: str | None,
    locality_a: str | None,
    taluka_b: str | None,
    locality_b: str | None,
) -> float:
    """Score geographic proximity across locality and taluka."""
    loc_a = (locality_a or "").strip().lower()
    loc_b = (locality_b or "").strip().lower()
    tal_a = (taluka_a or "").strip().lower()
    tal_b = (taluka_b or "").strip().lower()

    if loc_a and loc_b and loc_a == loc_b:
        return 1.0
    if tal_a and tal_b and tal_a == tal_b:
        return 0.6
    if loc_a and loc_b and (loc_a in loc_b or loc_b in loc_a):
        return 0.75
    return 0.0


def compute_time_proximity(ref_date: date, candidate_date: date | None) -> float:
    """Compute time proximity in [0.0, 1.0] (1.0 within 7 days, smooth decay over 3 years)."""
    if candidate_date is None:
        return 0.5
    days_diff = abs((ref_date - candidate_date).days)
    if days_diff <= 7:
        return 1.0
    if days_diff <= 30:
        return 0.9
    if days_diff <= 90:
        return 0.75
    return round(max(0.0, math.exp(-days_diff / 730.0)), 4)


def classify_duplicate_score(score: float) -> str:
    """Map duplicate score to policy alert level."""
    if score >= 0.85:
        return "PROBABLE_DUPLICATE"
    if score >= 0.65:
        return "POSSIBLE_RELATED"
    return "NONE"


def detect_duplicate_candidates(
    session: Session,
    *,
    new_grievance_id: str,
    complaint_text: str,
    category_id: str | None,
    taluka: str | None,
    locality: str | None,
    submission_date: datetime,
    top_k: int = 5,
    settings: Settings | None = None,
) -> tuple[list[dict[str, object]], float]:
    """Score potential duplicates using 0.60*text + 0.25*location + 0.15*time.

    Never merges or discards any grievance; preserves all grievance IDs.
    """
    cfg = settings or get_settings()
    query_vec = compute_embedding(
        complaint_text, dim=cfg.embedding_dim, is_query=True, settings=cfg
    )
    ref_date = submission_date.date()

    stmt = select(GrievanceEmbedding).where(GrievanceEmbedding.sensitive.is_(False))
    pre_filters = []
    if category_id:
        pre_filters.append(GrievanceEmbedding.category_id == category_id)
    if taluka and taluka.strip():
        pre_filters.append(GrievanceEmbedding.taluka.ilike(taluka.strip()))
    if locality and locality.strip():
        pre_filters.append(GrievanceEmbedding.locality.ilike(locality.strip()))
    if pre_filters:
        stmt = stmt.where(or_(*pre_filters))

    dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"
    if dialect_name == "postgresql":
        try:
            stmt = stmt.order_by(GrievanceEmbedding.embedding.cosine_distance(query_vec)).limit(
                max(top_k * 12, 80)
            )
        except Exception as exc:
            logger.debug("PostgreSQL duplicate cosine pre-filter skipped (%s)", exc)

    candidates = list(session.scalars(stmt).all())

    matches: list[dict[str, object]] = []
    for cand in candidates:
        if cand.grievance_id == new_grievance_id:
            continue
        # Determine candidate relevance flags
        same_loc = bool(
            locality and cand.locality and locality.strip().lower() == cand.locality.strip().lower()
        )
        same_cat = bool(category_id and cand.category_id == category_id)
        same_taluka = bool(
            taluka and cand.taluka and taluka.strip().lower() == cand.taluka.strip().lower()
        )
        # Include candidates matching location OR category OR taluka
        # (feature-hash embeddings have low cosine; we rely on combined scoring)
        if not (same_loc or same_cat or same_taluka):
            continue

        text_sim = compute_text_similarity(
            complaint_text, cand.redacted_summary or "", query_vec, cand.embedding
        )
        loc_sim = compute_location_similarity(taluka, locality, cand.taluka, cand.locality)
        time_prox = compute_time_proximity(ref_date, cand.submission_date)

        dup_score = round(0.60 * text_sim + 0.25 * loc_sim + 0.15 * time_prox, 4)
        alert_level = classify_duplicate_score(dup_score)
        if alert_level != "NONE" or dup_score >= 0.55:
            status_norm = (cand.status or "").strip()
            is_closed_hist = cand.source_type == "history" and status_norm.lower() in {
                "closed",
                "resolved",
            }
            if is_closed_hist:
                match_note = (
                    f"Closed historical pattern ({status_norm}); "
                    "preserved both grievance IDs; no silent merge."
                )
            elif cand.source_type == "history":
                match_note = (
                    f"Open historical pattern ({status_norm or 'ACTIVE'}); "
                    "preserved both grievance IDs; no silent merge."
                )
            else:
                match_note = (
                    f"Active live duplicate candidate ({status_norm or 'ACTIVE'}); "
                    "preserved both grievance IDs; no silent merge."
                )
            matches.append(
                {
                    "new_grievance_id": new_grievance_id,
                    "related_grievance_id": cand.grievance_id,
                    "related_source_type": cand.source_type,
                    "related_status": cand.status,
                    "duplicate_score": dup_score,
                    "text_similarity": text_sim,
                    "location_similarity": loc_sim,
                    "time_proximity": time_prox,
                    "alert_level": alert_level,
                    "review_status": (
                        "PENDING_REVIEW" if alert_level != "NONE" else "INFORMATIONAL"
                    ),
                    "note": match_note,
                }
            )

    matches.sort(key=lambda m: float(m["duplicate_score"]), reverse=True)  # type: ignore[arg-type]
    top_matches = matches[:top_k]
    max_score = max((float(m["duplicate_score"]) for m in top_matches), default=0.0)  # type: ignore[arg-type]
    return top_matches, max_score


def detect_cluster_surge(
    session: Session,
    *,
    matches: list[dict[str, object]],
    category_id: str | None,
    locality: str | None,
    submission_date: datetime,
    surge_threshold: int = 3,
) -> tuple[bool, int]:
    """Detect chronic recurring grievance surge (>=3 recent related cases in 30 days)."""
    related_count = sum(
        1 for m in matches if m.get("alert_level") in {"PROBABLE_DUPLICATE", "POSSIBLE_RELATED"}
    )
    if not category_id or not locality:
        return related_count >= surge_threshold, related_count

    cutoff = submission_date.date() - timedelta(days=30)
    recent_embeddings = session.scalars(
        select(GrievanceEmbedding.grievance_id).where(
            GrievanceEmbedding.category_id == category_id,
            GrievanceEmbedding.locality.ilike(locality.strip()),
            GrievanceEmbedding.submission_date >= cutoff,
        )
    ).all()
    total_recent = max(related_count, len(set(recent_embeddings)))
    return total_recent >= surge_threshold, total_recent
