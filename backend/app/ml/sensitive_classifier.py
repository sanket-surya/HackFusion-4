"""Dedicated ML classifier for detecting sensitive / safety-critical grievances."""

from __future__ import annotations

import json
import logging
import platform
import re
import warnings
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.base import clone
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import VotingClassifier
from sklearn.exceptions import InconsistentVersionWarning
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
from backend.app.services.embeddings import expand_and_normalize
from backend.app.services.intake_nlp import _transliterate_to_english, detect_language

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


class ClassifierCompatibilityError(RuntimeError):
    """Raised when the sensitive-case classifier artifact is incompatible with runtime sklearn."""


_NEGATION_DISCLAIMER_RE = re.compile(
    r"\b(?:"
    r"(?:not|never|no|isn't|isnt|wasn't|wasnt|aren't|arent)\s+"
    r"(?:a\s+|an\s+|any\s+|about\s+|related\s+to\s+)?"
    r"(?:women\s+safety|harassment|child\s+safety|abuse|threat|assault|electrical\s+hazard|"
    r"exposed\s+wire|confidential\s+medical|safety|sensitive)"
    r"(?:\s+(?:issue|concern|case|matter|problem|complaint|incident|risk))?"
    r")",
    re.IGNORECASE,
)
_DEVANAGARI_NEGATION_RE = re.compile(
    r"(?:महिला\s+सुरक्षा|छेडछाड|बाल\s+सुरक्षा|धमकी|उघड्या\s+तारा)\s*"
    r"(?:समस्या|तक्रार|प्रकरण|विषय|मामला)?\s*(?:नाही|नहीं)(?:\s+आहे|\s+है)?",
)
_CLAUSE_SPLIT_RE = re.compile(r"[.!?;।\n]+|\b(?:but|however|yet|though)\b|पण|परंतु|लेकिन", re.I)


def _strip_explicit_negated_sensitive_clauses(text: str) -> tuple[str, bool]:
    """Remove only explicitly negated sensitive disclaimer clauses, preserving all other text."""
    raw = str(text or "")
    changed = False
    kept_parts: list[str] = []
    for part in _CLAUSE_SPLIT_RE.split(raw):
        cleaned = _NEGATION_DISCLAIMER_RE.sub("", part)
        cleaned = _DEVANAGARI_NEGATION_RE.sub("", cleaned).strip(" ,:-")
        if cleaned != part.strip(" ,:-"):
            changed = True
        if cleaned:
            kept_parts.append(cleaned)
    return ". ".join(kept_parts).strip(), changed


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
    runtime_env = {
        "sklearn_version": sklearn.__version__,
        "joblib_version": joblib.__version__,
        "python_version": platform.python_version(),
    }
    report: dict[str, Any] = {
        "model_name": best_name,
        "model_version": model_version,
        "trained_at": trained_at,
        **runtime_env,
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
        **runtime_env,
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
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", InconsistentVersionWarning)
        bundle = joblib.load(path)
    inconsistent_warnings = [
        str(w.message)
        for w in caught
        if w.category is not None and issubclass(w.category, InconsistentVersionWarning)
    ]
    known_places = bundle.get("known_places") or []
    bundle["_place_regex"] = _compile_place_regex(known_places)
    bundle["_inconsistent_version_warnings"] = inconsistent_warnings
    return dict(bundle)


def _is_bundle_compatible(bundle: dict[str, Any]) -> bool:
    artifact_sklearn = str(bundle.get("sklearn_version") or "")
    if not artifact_sklearn or artifact_sklearn != sklearn.__version__:
        return False
    return not bool(bundle.get("_inconsistent_version_warnings"))


def clear_sensitive_classifier_cache() -> None:
    """Clear cached joblib classifier artifact (used in tests)."""
    _load_bundle.cache_clear()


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
    """Score complaint text using the offline ComplementNB sensitive-case classifier."""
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
    is_sensitive = nb_prob >= threshold

    # Recall-first negation guard: only suppress if an explicit negated disclaimer
    # (e.g. "not a women safety issue") accounts for the score and remaining text is routine.
    if is_sensitive:
        residual_raw, had_negation = _strip_explicit_negated_sensitive_clauses(text)
        if had_negation:
            if not residual_raw:
                nb_prob = 0.0
                is_sensitive = False
            else:
                residual_prepared = prepare_sensitive_text(
                    residual_raw, place_regex=bundle.get("_place_regex")
                )
                if residual_prepared:
                    residual_prob = float(pipeline.predict_proba([residual_prepared])[0, 1])
                    if residual_prob < threshold:
                        nb_prob = residual_prob
                        is_sensitive = False

    prob_rounded = round(max(0.0, min(1.0, nb_prob)), 4)
    return SensitivePrediction(
        is_sensitive=is_sensitive,
        probability=prob_rounded,
        threshold=threshold,
        model_name=nb_name,
        model_version=model_version,
        model_loaded=True,
    )


def predict_sensitivity_any(
    *texts: str | None, settings: Settings | None = None
) -> SensitivePrediction:
    """Evaluate sensitivity across multiple text variants without cross-dilution.

    Returns the highest-risk prediction across distinct non-empty inputs (e.g. both
    original_text and a citizen-edited description).
    """
    unique_texts: list[str] = []
    seen: set[str] = set()
    for raw in texts:
        cleaned = (raw or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            unique_texts.append(cleaned)

    if not unique_texts:
        return predict_sensitivity("", settings=settings)

    preds = [predict_sensitivity(t, settings=settings) for t in unique_texts]
    return max(preds, key=lambda p: (bool(p.is_sensitive), float(p.probability)))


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
    inconsistent_warnings = bundle.get("_inconsistent_version_warnings") or []
    compatible = _is_bundle_compatible(bundle)
    return {
        "status": "ok" if compatible else "incompatible_version",
        "mode": "local_complement_nb",
        "model_loaded": True,
        "model_name": bundle.get("model_name"),
        "model_version": bundle.get("model_version"),
        "sklearn_version": sklearn.__version__,
        "artifact_sklearn_version": bundle.get("sklearn_version"),
        "joblib_version": joblib.__version__,
        "artifact_joblib_version": bundle.get("joblib_version"),
        "version_compatible": compatible,
        "warning_count": len(inconsistent_warnings),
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


def ensure_classifier_ready(
    settings: Settings | None = None,
    *,
    retrain_on_mismatch: bool = True,
) -> dict[str, object]:
    """Verify artifact/runtime scikit-learn compatibility; retrain or raise cleanly on mismatch."""
    cfg = settings or get_settings()
    if not getattr(cfg, "sensitive_classifier_enabled", True):
        return {"status": "disabled", "model_loaded": False}

    status = get_classifier_status(cfg)
    if status.get("model_loaded") and status.get("version_compatible"):
        return status

    artifact_path = _resolve_artifact_path(cfg)
    reason = (
        f"Sensitive classifier artifact ({status.get('artifact_sklearn_version') or 'missing'}) "
        f"is incompatible with runtime scikit-learn {sklearn.__version__}."
    )
    if not retrain_on_mismatch:
        raise ClassifierCompatibilityError(reason)

    logger.warning("%s Retraining artifact at %s.", reason, artifact_path)
    try:
        train_and_save_sensitive_classifier(artifact_path=artifact_path)
    except Exception as exc:
        raise ClassifierCompatibilityError(f"{reason} Auto-retrain failed: {exc}") from exc

    refreshed = get_classifier_status(cfg)
    if not (refreshed.get("model_loaded") and refreshed.get("version_compatible")):
        raise ClassifierCompatibilityError(
            f"Classifier remains incompatible after retrain: {refreshed}"
        )
    return refreshed
