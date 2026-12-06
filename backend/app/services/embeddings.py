"""Multilingual embeddings (HF E5 / OpenAI-compatible) with deterministic 384-dim hash fallback."""

from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from backend.app.config import Settings

logger = logging.getLogger(__name__)
_EMBED_CACHE_MAX = 1024
_EMBED_CACHE: OrderedDict[tuple[str, str, int, str], list[float]] = OrderedDict()
_EMBED_CACHE_LOCK = threading.Lock()

# Lightweight Marathi / Hindi / domain synonym expansion so queries in Devanagari,
# transliteration, or English share semantic subspaces without external downloads.
DOMAIN_EXPANSIONS: dict[str, str] = {
    "खड्डा": "pothole road damage",
    "खड्डे": "pothole road damage",
    "रस्ता": "road pothole infrastructure",
    "गटार": "drainage drain blocked overflowing",
    "नाला": "drainage drain blocked waterlogging",
    "ड्रेनेज": "drainage drain blocked",
    "पाणी": "water supply pipeline leakage",
    "गळती": "leakage pipeline water",
    "कचरा": "waste garbage litter dumping",
    "दिवा": "streetlight light electricity",
    "दिवे": "streetlight light electricity",
    "तार": "wire cable electrical hazard",
    "वीज": "electricity power wire",
    "महिला": "women safety harassment confidential",
    "बाल": "child safety protection confidential",
    "मुलगी": "women child safety",
    "गोपनीय": "confidential protected sensitive",
    "पाथ्रड": "pathrad himayatnagar",
    "पाथरी": "pathrad",
    "जांब": "jamb mukhed",
    "गड्ढा": "pothole road damage",
    "सड़क": "road infrastructure",
    "नाली": "drainage drain blocked",
    "जल": "water supply",
    "बिजली": "electricity streetlight wire",
    "गोपनीयता": "confidential sensitive",
    "two-wheelers": "two wheeler motorcycle scooter bike road pothole",
    "two-wheeler": "two wheeler motorcycle scooter bike road pothole",
    "swerving": "difficulty passing traffic hazard",
    "recurred": "happened again repeat recurring unresolved",
    "again": "recurred repeat recurring",
    "happened again": "recurred repeat recurring unresolved",
    "drainage": "drain blocked overflowing waterlogging",
    "drain": "drainage blocked overflowing waterlogging",
    "problem": "issue complaint problem",
    "issue": "problem complaint issue",
    "overflowing": "blocked drainage water stagnating",
    "confidentially": "confidential protected privacy sensitive",
}

TOKEN_RE = re.compile(r"[\w\u0900-\u097F]+", re.UNICODE)


def format_embedding_corpus(
    *,
    text: str,
    category: str | None = None,
    subcategory: str | None = None,
    taluka: str | None = None,
    locality: str | None = None,
) -> str:
    """Build ancestor-prefixed hierarchical text for RAG & hybrid search indexing."""
    header_parts = [p.strip() for p in (category, subcategory) if p and p.strip()]
    geo_parts = [p.strip() for p in (taluka, locality) if p and p.strip()]
    prefix_segments = []
    if header_parts:
        prefix_segments.append(" > ".join(header_parts))
    if geo_parts:
        prefix_segments.append(", ".join(geo_parts))
    prefix = " | ".join(prefix_segments)
    return f"{prefix} | {text}".strip(" |") if prefix else text.strip()


def expand_and_normalize(text: str) -> str:
    """Expand known multilingual/civic synonyms and lowercase."""
    cleaned = text.strip().lower()
    extras: list[str] = []
    for key, expansion in DOMAIN_EXPANSIONS.items():
        if key in cleaned:
            extras.append(expansion)
    if extras:
        return f"{cleaned} {' '.join(extras)}"
    return cleaned


def _normalize_vector(raw_values: list[float], dim: int) -> list[float]:
    arr = np.asarray(raw_values, dtype=np.float32)
    if arr.ndim == 2:
        # Token-level matrix from HF feature-extraction -> mean-pool across tokens
        arr = arr.mean(axis=0)
    if arr.ndim != 1 or arr.shape[0] != dim:
        raise ValueError(f"Embedding dimension mismatch: expected {dim}, got {arr.shape}")
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return [round(float(x), 6) for x in arr]


def format_embedding_input(text: str, *, model_name: str, is_query: bool) -> str:
    """Apply E5 instruction prefixes when targeting E5 models; otherwise clean raw text."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    if "e5" in model_name.lower():
        prefix = "query: " if is_query else "passage: "
        if not cleaned.lower().startswith(("query:", "passage:")):
            return f"{prefix}{cleaned}"
    return cleaned


def compute_hash_embedding(text: str, dim: int = 384) -> list[float]:
    """Generate a normalized offline 384-dim feature-hashed embedding (char + word n-grams)."""
    normalized = expand_and_normalize(text)
    vec = np.zeros(dim, dtype=np.float32)

    tokens = TOKEN_RE.findall(normalized)
    if not tokens:
        return [0.0] * dim

    features: list[tuple[str, float]] = []
    for i, tok in enumerate(tokens):
        features.append((f"w:{tok}", 2.0))
        if i + 1 < len(tokens):
            features.append((f"w2:{tok}_{tokens[i + 1]}", 1.5))
        padded = f"<{tok}>"
        for n in (3, 4):
            if len(padded) >= n:
                for j in range(len(padded) - n + 1):
                    features.append((f"c{n}:{padded[j : j + n]}", 0.6))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "little")
        idx = h % dim
        sign = 1.0 if ((h >> 17) & 1) == 0 else -1.0
        vec[idx] += sign * weight

    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec = vec / norm
    return [round(float(x), 6) for x in vec]


def _hf_feature_extraction(formatted_text: str, cfg: Settings, dim: int) -> list[float]:
    import httpx

    model = cfg.embedding_model.strip() or "intfloat/multilingual-e5-small"
    url = f"https://router.huggingface.co/hf-inference/models/{model}/pipeline/feature-extraction"
    resp = httpx.post(
        url,
        headers={"Authorization": f"Bearer {cfg.hf_api_token.strip()}"},
        json={"inputs": formatted_text},
        timeout=15.0,
    )
    resp.raise_for_status()
    data: Any = resp.json()
    if isinstance(data, list) and data and isinstance(data[0], list):
        arr = np.asarray(data, dtype=np.float32)
        if arr.ndim == 3:
            arr = arr[0]
        if arr.ndim == 2:
            arr = arr.mean(axis=0)
        return _normalize_vector(arr.tolist(), dim)
    if isinstance(data, list):
        return _normalize_vector([float(v) for v in data], dim)
    raise ValueError("Unexpected HuggingFace feature-extraction payload format.")


def _openai_compatible_embedding(formatted_text: str, cfg: Settings, dim: int) -> list[float]:
    import httpx

    base = cfg.embedding_api_base_url.strip().rstrip("/")
    url = f"{base}/embeddings"
    resp = httpx.post(
        url,
        headers={"Authorization": f"Bearer {cfg.embedding_api_key.strip()}"},
        json={
            "model": cfg.embedding_model.strip() or "intfloat/multilingual-e5-small",
            "input": formatted_text,
        },
        timeout=15.0,
    )
    resp.raise_for_status()
    payload = resp.json()
    vec_raw = payload["data"][0]["embedding"]
    return _normalize_vector([float(v) for v in vec_raw], dim)


def clear_embedding_cache() -> None:
    """Clear in-memory embedding cache (used in tests)."""
    with _EMBED_CACHE_LOCK:
        _EMBED_CACHE.clear()


def compute_embedding(
    text: str,
    dim: int = 384,
    *,
    is_query: bool = False,
    settings: Settings | None = None,
) -> list[float]:
    """Compute multilingual dense embeddings (HF E5 / OpenAI-compatible) with hash fallback."""
    from backend.app.config import get_settings
    from backend.app.services.circuit_breaker import get_circuit_breaker

    cfg = settings or get_settings()
    mode = cfg.active_embedding_mode
    if mode in {"hf_inference", "openai_compatible_embeddings"} and text.strip():
        model_name = cfg.embedding_model.strip() or "intfloat/multilingual-e5-small"
        formatted = format_embedding_input(text, model_name=model_name, is_query=is_query)
        cache_key = (mode, model_name, dim, formatted)
        with _EMBED_CACHE_LOCK:
            cached = _EMBED_CACHE.get(cache_key)
            if cached is not None:
                _EMBED_CACHE.move_to_end(cache_key)
                return list(cached)

        def _remote_embed() -> list[float]:
            if mode == "hf_inference":
                return _hf_feature_extraction(formatted, cfg, dim)
            return _openai_compatible_embedding(formatted, cfg, dim)

        try:
            vec = get_circuit_breaker("embeddings").call(_remote_embed, fallback=None)
            if vec is not None:
                with _EMBED_CACHE_LOCK:
                    _EMBED_CACHE[cache_key] = list(vec)
                    while len(_EMBED_CACHE) > _EMBED_CACHE_MAX:
                        _EMBED_CACHE.popitem(last=False)
                return vec
        except Exception as exc:
            logger.warning("Remote embedding (%s) failed, using hash fallback (%s)", mode, exc)

    return compute_hash_embedding(text, dim=dim)


def cosine_similarity(a: Iterable[float], b: Iterable[float]) -> float:
    """Compute bounded cosine similarity in [0.0, 1.0]."""
    va = np.asarray(list(a), dtype=np.float32)
    vb = np.asarray(list(b), dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom <= 1e-12:
        return 0.0
    sim = float(np.dot(va, vb) / denom)
    if math.isnan(sim):
        return 0.0
    return max(0.0, min(1.0, sim))
