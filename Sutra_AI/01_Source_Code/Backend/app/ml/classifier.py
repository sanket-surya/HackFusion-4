"""ML classifier facade re-exporting ComplementNB prediction entrypoints."""

from backend.app.ml.sensitive_classifier import (
    SensitivePrediction,
    predict_sensitivity,
    predict_sensitivity_any,
)

__all__ = ["SensitivePrediction", "predict_sensitivity", "predict_sensitivity_any"]
