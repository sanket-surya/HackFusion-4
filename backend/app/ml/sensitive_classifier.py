"""Dedicated ML classifier for detecting sensitive / safety-critical grievances."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import VotingClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    f1_score,
    fbeta_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.naive_bayes import ComplementNB
from sklearn.pipeline import FeatureUnion, Pipeline
from sklearn.svm import LinearSVC

from backend.app.config import Settings, get_settings
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.embeddings import expand_and_normalize
from backend.app.services.intake_llm import _transliterate_to_english, detect_language

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ARTIFACT_PATH = (
    Path(__file__).resolve().parent / "artifacts" / "sensitive_classifier.joblib"
)
DEFAULT_METRICS_PATH = (
    Path(__file__).resolve().parent / "artifacts" / "sensitive_classifier_metrics.json"
)
DEFAULT_HISTORY_CSV = _REPO_ROOT / "mock_grievance_history (1).csv"

# Lightweight morphological/domain normalization so trained word/char features
# generalize across inflected safety phrasings without hardcoding category IDs.
_LEMMA_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bharass(?:ed|ing|es|ment)?\b", re.IGNORECASE), "harass harassment"),
    (re.compile(r"\bthreat(?:en|ened|ening|s)?\b", re.IGNORECASE), "threat"),
    (re.compile(r"\bassault(?:ed|ing|s)?\b", re.IGNORECASE), "assault threat"),
    (re.compile(r"\babuse(?:d|s)?\b|\babusing\b", re.IGNORECASE), "abuse protection"),
    (re.compile(r"\bchildren\b", re.IGNORECASE), "child"),
    (re.compile(r"\bwoman\b", re.IGNORECASE), "woman women"),
    (
        re.compile(r"\b(?:live|hanging)\s+(?:electric(?:al)?\s+)?wire\b", re.IGNORECASE),
        "exposed wire electrical hazard",
    ),
    (re.compile(r"\belectric(?:al)?\s+shock\b", re.IGNORECASE), "electrical hazard exposed wire"),
    (re.compile(r"\bconfidential(?:ly|ity)?\b", re.IGNORECASE), "confidential sensitive"),
    (
        re.compile(r"\bstalk(?:ed|ing|s)?\b|\bmolest(?:ed|ing|ation)?\b", re.IGNORECASE),
        "harassment women safety",
    ),
]


@dataclass(frozen=True)
class SensitivePrediction:
    """Result from the dedicated trained sensitive-case ML classifier."""

    is_sensitive: bool
    probability: float
    threshold: float
    model_name: str
    model_version: str
    model_loaded: bool


def _compile_place_regex(known_places: Iterable[str]) -> re.Pattern[str] | None:
    cleaned = sorted({p.strip() for p in known_places if p and p.strip()}, key=len, reverse=True)
    if not cleaned:
        return None
    return re.compile(r"\b(?:" + "|".join(re.escape(p) for p in cleaned) + r")\b", re.IGNORECASE)


def prepare_sensitive_text(
    text: str,
    *,
    known_places: Iterable[str] = (),
    place_regex: re.Pattern[str] | None = None,
) -> str:
    """Normalize multilingual, morphological, and geographic tokens for ML inference."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    lang = detect_language(raw, "en")
    translated = _transliterate_to_english(raw, lang)
    expanded = expand_and_normalize(translated)
    regex = place_regex if place_regex is not None else _compile_place_regex(known_places)
    if regex is not None:
        expanded = regex.sub(" LOCATION ", expanded)
    for pat, repl in _LEMMA_PATTERNS:
        expanded = pat.sub(repl, expanded)
    return re.sub(r"\s+", " ", expanded).strip()


def _make_text_features() -> FeatureUnion:
    return FeatureUnion(
        [
            (
                "word",
                TfidfVectorizer(
                    ngram_range=(1, 2),
                    min_df=1,
                    sublinear_tf=True,
                    stop_words="english",
                ),
            ),
            (
                "char",
                TfidfVectorizer(
                    analyzer="char_wb",
                    ngram_range=(3, 5),
                    min_df=2,
                    sublinear_tf=True,
                ),
            ),
        ]
    )


def _build_candidate_pipelines() -> dict[str, Pipeline]:
    nb_pipe = Pipeline(
        [
            ("features", _make_text_features()),
            ("clf", ComplementNB(alpha=0.25)),
        ]
    )
    lr_pipe = Pipeline(
        [
            ("features", _make_text_features()),
            (
                "clf",
                LogisticRegression(
                    class_weight="balanced",
                    C=2.0,
                    max_iter=1000,
                    random_state=42,
                ),
            ),
        ]
    )
    svc_pipe = Pipeline(
        [
            ("features", _make_text_features()),
            (
                "clf",
                CalibratedClassifierCV(
                    LinearSVC(class_weight="balanced", C=0.5, random_state=42),
                    cv=3,
                ),
            ),
        ]
    )
    ens_pipe = VotingClassifier(
        estimators=[
            ("nb", clone(nb_pipe)),
            ("lr", clone(lr_pipe)),
        ],
        voting="soft",
        weights=[1.0, 1.0],
    )
    return {
        "complement_nb": nb_pipe,
        "logreg_balanced": lr_pipe,
        "calibrated_linearsvc": svc_pipe,
        "soft_vote_nb_logreg": Pipeline([("model", ens_pipe)]),
    }


def _tune_threshold(y_true: np.ndarray, probs: np.ndarray) -> tuple[float, dict[str, Any]]:
    """Select decision threshold prioritizing sensitive recall while guarding precision."""
    best_thresh = 0.50
    best_score = -1.0
    best_metrics: dict[str, Any] = {}

    for thresh in np.linspace(0.30, 0.70, 9):
        preds = (probs >= thresh).astype(int)
        prec = float(precision_score(y_true, preds, zero_division=0))
        rec = float(recall_score(y_true, preds, zero_division=0))
        f1 = float(f1_score(y_true, preds, zero_division=0))
        f2 = float(fbeta_score(y_true, preds, beta=2.0, zero_division=0))
        # Prefer high F2 (recall-weighted) provided precision stays >= 0.75
        feasible = 1.0 if prec >= 0.75 else 0.0
        score = feasible * 10.0 + f2
        if score > best_score:
            best_score = score
            best_thresh = round(float(thresh), 2)
            tn, fp, fn, tp = confusion_matrix(y_true, preds, labels=[0, 1]).ravel()
            best_metrics = {
                "threshold": best_thresh,
                "precision": round(prec, 4),
                "recall": round(rec, 4),
                "f1": round(f1, 4),
                "f2": round(f2, 4),
                "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
            }
    return best_thresh, best_metrics


def train_and_save_sensitive_classifier(
    *,
    dataset_path: Path | str = DEFAULT_HISTORY_CSV,
    artifact_path: Path | str = DEFAULT_ARTIFACT_PATH,
    metrics_path: Path | str = DEFAULT_METRICS_PATH,
) -> dict[str, Any]:
    """Train, cross-validate, compare, and persist the sensitive-case classifier."""
    csv_path = Path(dataset_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"Training CSV not found: {csv_path}")

    raw_df = pd.read_csv(csv_path, encoding="utf-8-sig")
    required_cols = {"complaint_text", "sensitive"}
    missing_cols = required_cols - set(raw_df.columns)
    if missing_cols:
        raise ValueError(f"Dataset missing required columns: {sorted(missing_cols)}")

    clean_df = raw_df.dropna(subset=["complaint_text", "sensitive"]).copy()
    dedup_df = clean_df.drop_duplicates(subset=["complaint_text"]).reset_index(drop=True)

    places_series: list[str] = []
    for col in ("broad_location_locality", "broad_location_taluka"):
        if col in dedup_df.columns:
            places_series.extend(dedup_df[col].dropna().astype(str).tolist())
    known_places = sorted(
        {p.strip() for p in places_series if p and p.strip()},
        key=len,
        reverse=True,
    )
    place_regex = _compile_place_regex(known_places)

    texts = dedup_df["complaint_text"].astype(str).map(
        lambda t: prepare_sensitive_text(t, place_regex=place_regex)
    )
    y = dedup_df["sensitive"].astype(bool).astype(int).to_numpy()
    groups = texts.to_numpy()

    sgkf = StratifiedGroupKFold(n_splits=5)
    candidates = _build_candidate_pipelines()
    model_results: dict[str, dict[str, Any]] = {}

    best_name = ""
    best_rank_key: tuple[float, float] = (-1.0, -1.0)
    best_threshold = 0.50

    for name, pipeline in candidates.items():
        oof_probs = np.zeros(len(dedup_df), dtype=float)
        for train_idx, test_idx in sgkf.split(texts, y, groups=groups):
            fold_model = clone(pipeline)
            fold_model.fit(texts.iloc[train_idx], y[train_idx])
            oof_probs[test_idx] = fold_model.predict_proba(texts.iloc[test_idx])[:, 1]

        pr_auc = round(float(average_precision_score(y, oof_probs)), 4)
        roc_auc = round(float(roc_auc_score(y, oof_probs)), 4)
        tuned_thresh, tuned_stats = _tune_threshold(y, oof_probs)
        model_results[name] = {
            "pr_auc": pr_auc,
            "roc_auc": roc_auc,
            **tuned_stats,
        }
        rank_key = (float(tuned_stats["f2"]), pr_auc)
        if rank_key > best_rank_key:
            best_rank_key = rank_key
            best_name = name
            best_threshold = tuned_thresh

    final_model = clone(candidates[best_name])
    final_model.fit(texts, y)

    model_version = "1.0.0"
    trained_at = datetime.now(UTC).isoformat()
    report: dict[str, Any] = {
        "model_name": best_name,
        "model_version": model_version,
        "trained_at": trained_at,
        "dataset_path": csv_path.name,
        "raw_rows": len(raw_df),
        "deduplicated_rows": len(dedup_df),
        "unique_masked_templates": int(texts.nunique()),
        "positive_rows": int(y.sum()),
        "negative_rows": int(len(y) - y.sum()),
        "cv_strategy": "StratifiedGroupKFold(n_splits=5, grouped_by=masked_template)",
        "selected_threshold": best_threshold,
        "selected_metrics": model_results[best_name],
        "model_comparison": model_results,
    }

    out_artifact = Path(artifact_path)
    out_artifact.parent.mkdir(parents=True, exist_ok=True)
    bundle = {
        "pipeline": final_model,
        "known_places": known_places,
        "threshold": best_threshold,
        "model_name": best_name,
        "model_version": model_version,
        "metrics_summary": report,
    }
    joblib.dump(bundle, out_artifact)

    out_metrics = Path(metrics_path)
    out_metrics.parent.mkdir(parents=True, exist_ok=True)
    out_metrics.write_text(json.dumps(report, indent=2), encoding="utf-8")

    clear_sensitive_classifier_cache()
    return report


@lru_cache(maxsize=4)
def _load_bundle(resolved_path: str) -> dict[str, Any] | None:
    path = Path(resolved_path)
    if not path.exists():
        logger.warning("Sensitive classifier artifact not found at %s", path)
        return None
    bundle = joblib.load(path)
    known_places = bundle.get("known_places") or []
    bundle["_place_regex"] = _compile_place_regex(known_places)
    return dict(bundle)


_SENSITIVE_ZS_LABEL = (
    "sensitive personal safety, harassment, child protection, "
    "electrical threat, or confidential medical concern"
)
_ROUTINE_ZS_LABEL = (
    "routine civic infrastructure, water, sanitation, road, or administrative request"
)


@lru_cache(maxsize=256)
def _cached_hf_transformer_score(
    model_name: str,
    token: str,
    text: str,
) -> float | None:
    """Call HuggingFace router for zero-shot / sequence sensitive score inside circuit breaker."""
    import httpx

    url = f"https://router.huggingface.co/hf-inference/models/{model_name}"
    headers = {"Authorization": f"Bearer {token}"}

    def _call() -> float:
        resp = httpx.post(
            url,
            headers=headers,
            json={
                "inputs": text[:1000],
                "parameters": {
                    "candidate_labels": [_SENSITIVE_ZS_LABEL, _ROUTINE_ZS_LABEL],
                    "multi_label": False,
                },
            },
            timeout=10.0,
        )
        resp.raise_for_status()
        data: Any = resp.json()
        # Zero-shot response format: {"labels": [...], "scores": [...]}
        if isinstance(data, dict) and "labels" in data and "scores" in data:
            for lbl, sc in zip(data["labels"], data["scores"], strict=False):
                if lbl == _SENSITIVE_ZS_LABEL:
                    return float(sc)
        # Standard sequence classification format: [{"label": ..., "score": ...}] or nested
        items = data[0] if isinstance(data, list) and data and isinstance(data[0], list) else data
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict):
                    lbl = str(entry.get("label", "")).lower()
                    if any(k in lbl for k in ("sensitive", "label_1", "positive", "1")):
                        return float(entry.get("score", 0.0))
        raise ValueError(f"Unexpected HF transformer classification payload: {type(data).__name__}")

    try:
        return get_circuit_breaker("sensitive_transformer").call(_call, fallback=None)
    except Exception as exc:
        logger.warning(
            "HF sensitive transformer (%s) failed, using NB baseline (%s)",
            model_name,
            exc,
        )
        return None


def clear_sensitive_classifier_cache() -> None:
    """Clear cached joblib classifier artifact and HF score cache (used in tests)."""
    _load_bundle.cache_clear()
    _cached_hf_transformer_score.cache_clear()


def _resolve_artifact_path(settings: Settings | None = None) -> Path:
    cfg = settings or get_settings()
    raw = getattr(cfg, "sensitive_classifier_path", str(DEFAULT_ARTIFACT_PATH))
    p = Path(raw)
    return p if p.is_absolute() else (_REPO_ROOT / p)


def predict_sensitivity(
    text: str,
    *,
    settings: Settings | None = None,
) -> SensitivePrediction:
    """Score complaint text using ComplementNB baseline + optional IndicBERT/XLM-R ensemble."""
    cfg = settings or get_settings()
    if not getattr(cfg, "sensitive_classifier_enabled", True):
        return SensitivePrediction(
            is_sensitive=False,
            probability=0.0,
            threshold=0.5,
            model_name="disabled",
            model_version="0.0.0",
            model_loaded=False,
        )

    artifact_path = _resolve_artifact_path(cfg)
    bundle = _load_bundle(str(artifact_path))
    if bundle is None:
        return SensitivePrediction(
            is_sensitive=False,
            probability=0.0,
            threshold=0.5,
            model_name="unavailable",
            model_version="0.0.0",
            model_loaded=False,
        )

    pipeline = bundle["pipeline"]
    nb_name = str(bundle.get("model_name", "complement_nb"))
    model_version = str(bundle.get("model_version", "1.0.0"))
    configured_thresh = getattr(cfg, "sensitive_classifier_threshold", None)
    threshold = float(
        configured_thresh if configured_thresh is not None else bundle.get("threshold", 0.5)
    )

    prepared = prepare_sensitive_text(text, place_regex=bundle.get("_place_regex"))
    if not prepared:
        return SensitivePrediction(
            is_sensitive=False,
            probability=0.0,
            threshold=threshold,
            model_name=nb_name,
            model_version=model_version,
            model_loaded=True,
        )

    nb_prob = float(pipeline.predict_proba([prepared])[0, 1])
    final_prob = nb_prob
    effective_name = nb_name

    tf_enabled = bool(getattr(cfg, "sensitive_transformer_enabled", True))
    hf_token = str(getattr(cfg, "hf_api_token", "") or "").strip()
    tf_model = str(getattr(cfg, "sensitive_transformer_model", "") or "").strip()
    if tf_enabled and hf_token and tf_model and text.strip():
        tf_prob = _cached_hf_transformer_score(tf_model, hf_token, text.strip())
        if tf_prob is not None:
            w = float(getattr(cfg, "sensitive_transformer_weight", 0.50))
            blended = w * tf_prob + (1.0 - w) * nb_prob
            # Preserve NB high-recall baseline while catching cross-lingual transformer signals
            final_prob = max(nb_prob, blended)
            effective_name = f"{tf_model}+{nb_name}"

    prob_rounded = round(max(0.0, min(1.0, final_prob)), 4)
    return SensitivePrediction(
        is_sensitive=final_prob >= threshold,
        probability=prob_rounded,
        threshold=threshold,
        model_name=effective_name,
        model_version=model_version,
        model_loaded=True,
    )


def get_classifier_status(settings: Settings | None = None) -> dict[str, object]:
    """Return lightweight classifier status and validation metrics for /api/health."""
    cfg = settings or get_settings()
    if not getattr(cfg, "sensitive_classifier_enabled", True):
        return {"status": "disabled", "model_loaded": False}

    artifact_path = _resolve_artifact_path(cfg)
    bundle = _load_bundle(str(artifact_path))
    if bundle is None:
        return {
            "status": "missing_artifact",
            "model_loaded": False,
            "artifact_path": str(artifact_path),
        }

    summary = bundle.get("metrics_summary", {})
    selected = summary.get("selected_metrics", {})
    tf_active = bool(
        getattr(cfg, "sensitive_transformer_enabled", True)
        and str(getattr(cfg, "hf_api_token", "") or "").strip()
        and str(getattr(cfg, "sensitive_transformer_model", "") or "").strip()
    )
    return {
        "status": "ok",
        "model_loaded": True,
        "model_name": bundle.get("model_name"),
        "transformer_ensemble": (
            cfg.sensitive_transformer_model if tf_active else "offline_nb_only"
        ),
        "model_version": bundle.get("model_version"),
        "threshold": (
            cfg.sensitive_classifier_threshold
            if cfg.sensitive_classifier_threshold is not None
            else bundle.get("threshold")
        ),
        "cv_strategy": summary.get("cv_strategy"),
        "pr_auc": selected.get("pr_auc"),
        "recall": selected.get("recall"),
        "precision": selected.get("precision"),
    }
