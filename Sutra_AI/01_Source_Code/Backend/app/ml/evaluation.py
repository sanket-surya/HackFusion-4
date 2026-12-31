"""ML evaluation metrics loader (reads real persisted CV metrics — never fabricates)."""

from __future__ import annotations

import json
from typing import Any

from backend.app.ml.sensitive_classifier import DEFAULT_METRICS_PATH


def load_saved_metrics() -> dict[str, Any] | None:
    """Load persisted cross-validation metrics JSON generated during training."""
    if not DEFAULT_METRICS_PATH.is_file():
        return None
    return dict(json.loads(DEFAULT_METRICS_PATH.read_text(encoding="utf-8")))


__all__ = ["load_saved_metrics"]
