"""ML model loading, compatibility validation, and runtime health helper."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import sklearn

from backend.app.config import Settings, get_settings
from backend.app.ml.sensitive_classifier import (
    ClassifierCompatibilityError,
    _load_bundle,
    ensure_classifier_ready,
)


def get_model_health(settings: Settings | None = None) -> dict[str, Any]:
    """Return safe runtime health metadata for the local ComplementNB model."""
    cfg = settings or get_settings()
    if not cfg.sensitive_classifier_enabled:
        return {
            "status": "disabled",
            "enabled": False,
            "loaded": False,
        }
    path = Path(cfg.sensitive_classifier_path)
    if not path.is_file():
        return {
            "status": "missing_artifact",
            "enabled": True,
            "loaded": False,
            "artifact_path": str(path),
        }
    try:
        ensure_classifier_ready(cfg)
        bundle = _load_bundle(str(path.resolve()))
        return {
            "status": "ok",
            "enabled": True,
            "loaded": True,
            "model_name": bundle.get("model_name", "complement_nb"),
            "model_version": bundle.get("model_version", "unknown"),
            "sklearn_version": bundle.get("sklearn_version"),
            "runtime_sklearn_version": sklearn.__version__,
            "threshold": cfg.sensitive_classifier_threshold
            if cfg.sensitive_classifier_threshold is not None
            else bundle.get("threshold", 0.45),
        }
    except ClassifierCompatibilityError as exc:
        return {
            "status": "incompatible",
            "enabled": True,
            "loaded": False,
            "detail": str(exc),
        }
    except Exception as exc:
        return {
            "status": "error",
            "enabled": True,
            "loaded": False,
            "detail": str(exc),
        }


__all__ = ["ClassifierCompatibilityError", "ensure_classifier_ready", "get_model_health"]
