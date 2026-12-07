"""Offline-safe deterministic 384-dim semantic + multilingual text embeddings."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable

import numpy as np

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


def compute_embedding(text: str, dim: int = 384) -> list[float]:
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
