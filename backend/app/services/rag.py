"""Hybrid Case Memory / RAG retrieval (supporting evidence only; never a final decision)."""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import GrievanceEmbedding
from backend.app.services.embeddings import compute_embedding, cosine_similarity

logger = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"[\w\u0900-\u097F]+", re.UNICODE)
EVIDENCE_NOTICE = "Supporting evidence only. Not a final decision."


def _keyword_overlap(query: str, target: str) -> float:
    q_tokens = {t for t in TOKEN_RE.findall(query.lower()) if len(t) > 2}
    t_tokens = {t for t in TOKEN_RE.findall(target.lower()) if len(t) > 2}
    if not q_tokens or not t_tokens:
        return 0.0
    return len(q_tokens & t_tokens) / len(q_tokens)


def retrieve_supporting_cases(
    session: Session,
    *,
    query_text: str,
    category_id: str | None = None,
    taluka: str | None = None,
    locality: str | None = None,
    window_days: int | None = None,
    top_k: int = 5,
    exclude_grievance_id: str | None = None,
    settings: Settings | None = None,
) -> list[dict[str, object]]:
    """Retrieve top-k similar cases combining vector similarity, metadata filters, and FTS.

    Always returns redacted summaries for sensitive records and labels every item as
    supporting evidence only.
    """
    cfg = settings or get_settings()
    query_vec = compute_embedding(query_text, dim=cfg.embedding_dim)

    stmt = select(GrievanceEmbedding)
    if window_days is not None and window_days > 0:
        cutoff = date.today() - timedelta(days=window_days)
        stmt = stmt.where(
            (GrievanceEmbedding.submission_date.is_(None))
            | (GrievanceEmbedding.submission_date >= cutoff)
        )

    # On PostgreSQL + pgvector, push top-K vector pre-filtering down to the HNSW index
    dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"
    if dialect_name == "postgresql":
        try:
            stmt = stmt.order_by(GrievanceEmbedding.embedding.cosine_distance(query_vec)).limit(
                max(top_k * 8, 40)
            )
        except Exception as exc:
            logger.debug("PostgreSQL pgvector pre-filter skipped (%s)", exc)

    candidates = list(session.scalars(stmt).all())
    scored: list[tuple[float, GrievanceEmbedding]] = []

    taluka_norm = (taluka or "").strip().lower()
    locality_norm = (locality or "").strip().lower()

    for row in candidates:
        if exclude_grievance_id and row.grievance_id == exclude_grievance_id:
            continue
        vec_sim = cosine_similarity(query_vec, row.embedding)
        kw_score = _keyword_overlap(query_text, row.search_text)

        cat_boost = 0.14 if (category_id and row.category_id == category_id) else 0.0
        loc_boost = 0.0
        if locality_norm and (row.locality or "").strip().lower() == locality_norm:
            loc_boost = 0.14
        elif taluka_norm and (row.taluka or "").strip().lower() == taluka_norm:
            loc_boost = 0.07

        hybrid_score = min(1.0, (0.62 * vec_sim) + (0.20 * kw_score) + cat_boost + loc_boost)
        if hybrid_score > 0.15:
            scored.append((hybrid_score, row))

    scored.sort(key=lambda item: item[0], reverse=True)
    results: list[dict[str, object]] = []
    for score, row in scored[:top_k]:
        summary = row.redacted_summary
        if row.sensitive and not summary.startswith("[REDACTED"):
            summary = f"[REDACTED SENSITIVE RECORD] Category {row.category_id} in {row.taluka}"
        results.append(
            {
                "grievance_id": row.grievance_id,
                "source_type": row.source_type,
                "redacted_summary": summary,
                "category_id": row.category_id,
                "taluka": row.taluka,
                "locality": row.locality,
                "submission_date": (
                    row.submission_date.isoformat() if row.submission_date else None
                ),
                "status": row.status,
                "similarity": round(float(score), 4),
                "evidence_notice": EVIDENCE_NOTICE,
            }
        )
    return results


def index_live_grievance_embedding(
    session: Session,
    *,
    grievance_id: str,
    text: str,
    category_id: str | None,
    taluka: str | None,
    locality: str | None,
    submission_date: date,
    status: str,
    sensitive: bool,
    identity_hiding: bool,
    settings: Settings | None = None,
) -> None:
    """Index a live grievance into grievance_embeddings while respecting redaction rules."""
    cfg = settings or get_settings()
    emb_id = f"live:{grievance_id}"
    is_protected = sensitive or identity_hiding
    if is_protected:
        summary = f"[REDACTED SENSITIVE RECORD] Category {category_id} in {taluka or 'Nanded'}"
        search_text = f"Category {category_id} {taluka or ''}"
    else:
        summary = text
        search_text = f"{text} {taluka or ''} {locality or ''}".strip()

    vec = compute_embedding(search_text, dim=cfg.embedding_dim)
    existing = session.get(GrievanceEmbedding, emb_id)
    if existing is None:
        session.add(
            GrievanceEmbedding(
                id=emb_id,
                source_type="live",
                grievance_id=grievance_id,
                category_id=category_id,
                taluka=taluka,
                locality=locality,
                submission_date=submission_date,
                status=status,
                sensitive=is_protected,
                redacted_summary=summary,
                search_text=search_text,
                embedding=vec,
            )
        )
    else:
        existing.status = status
        existing.redacted_summary = summary
        existing.search_text = search_text
        existing.embedding = vec
