"""Machine-learning models and inference helpers for HackFusion 4.0."""

from backend.app.ml.sensitive_classifier import (
    SensitivePrediction,
    clear_sensitive_classifier_cache,
    get_classifier_status,
    predict_sensitivity,
    prepare_sensitive_text,
    train_and_save_sensitive_classifier,
)

__all__ = [
    "SensitivePrediction",
    "clear_sensitive_classifier_cache",
    "get_classifier_status",
    "predict_sensitivity",
    "prepare_sensitive_text",
    "train_and_save_sensitive_classifier",
]
