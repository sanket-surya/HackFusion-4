"""Deterministic confidence normalization and threshold enforcement."""

from __future__ import annotations

import math
from typing import Any

from backend.app.schemas.intake import ConfidenceLevel


def evaluate_confidence(raw_confidence: Any) -> tuple[float | None, ConfidenceLevel]:
    """Validate and classify AI extraction confidence strictly in Python.

    Rules:
      0.85 - 1.00 -> HIGH
      0.70 - 0.8499 -> MEDIUM
      0.00 - 0.6999 -> LOW
      missing, boolean, NaN/Inf, non-numeric, or outside [0, 1] -> INVALID
    """
    if raw_confidence is None or isinstance(raw_confidence, bool):
        return None, "INVALID"

    try:
        value = float(raw_confidence)
    except (TypeError, ValueError):
        return None, "INVALID"

    if math.isnan(value) or math.isinf(value):
        return None, "INVALID"

    if value < 0.0 or value > 1.0:
        return None, "INVALID"

    rounded = round(value, 4)
    if rounded >= 0.85:
        return rounded, "HIGH"
    if rounded >= 0.70:
        return rounded, "MEDIUM"
    return rounded, "LOW"


def confidence_explanation(confidence: float | None, level: ConfidenceLevel) -> str:
    """Return user-facing explanation emphasizing confidence is a recommendation metric."""
    if level == "INVALID":
        return (
            "Confidence score is missing, malformed, or out of range (INVALID). "
            "Mandatory human review is required."
        )
    if level == "LOW":
        return (
            f"Extraction confidence is LOW ({confidence:.2f}). This measures AI classification "
            "confidence only (not factual truth) and requires mandatory human review."
        )
    if level == "MEDIUM":
        return (
            f"Extraction confidence is MEDIUM ({confidence:.2f}). This is a recommendation only "
            "(not a verified fact); officer review is recommended."
        )
    return (
        f"Extraction confidence is HIGH ({confidence:.2f}). This reflects AI classification "
        "confidence only (not factual proof) and remains subject to all policy checks."
    )
