"""Real ML training and hyperparameter tuning (GridSearchCV) for Sutra AI.

Hardware-friendly (CPU-only, < 100 MB RAM, no large-model fine-tuning, no Redis).
Strictly prevents template leakage via GroupShuffleSplit / StratifiedGroupKFold
on masked complaint templates, separating Train (60%) / Val (20%) / Test (20%).

Outputs:
- backend/app/ml/artifacts/tuning_report.json (full metrics, best params, CMs, logs)
- backend/app/ml/artifacts/sensitive_classifier_candidate_v1.1.0.joblib (rollback-safe)
- backend/app/ml/artifacts/category_classifier_v1.0.0.joblib (advisory/eval artifact)
"""

from __future__ import annotations

import json
import platform
import shutil
import sys
import time
import tracemalloc
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.calibration import CalibratedClassifierCV
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    fbeta_score,
    make_scorer,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import GridSearchCV, GroupShuffleSplit, StratifiedGroupKFold
from sklearn.naive_bayes import ComplementNB, MultinomialNB
from sklearn.pipeline import FeatureUnion, Pipeline
from sklearn.svm import LinearSVC

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.ml.sensitive_classifier import (
    DEFAULT_ARTIFACT_PATH,
    _compile_place_regex,
    _strip_explicit_negated_sensitive_clauses,
    prepare_sensitive_text,
)
from backend.app.services.duplicates import (
    compute_location_similarity,
    compute_text_similarity,
    compute_time_proximity,
)
from backend.app.services.embeddings import compute_embedding
from backend.app.services.rag import _keyword_overlap

ARTIFACTS_DIR = REPO_ROOT / "backend" / "app" / "ml" / "artifacts"
HIST_CSV = REPO_ROOT / "mock_grievance_history (1).csv"
CAT_CSV = REPO_ROOT / "grievance_category_master (1).csv"
DEPT_CSV = REPO_ROOT / "department_directory (1).csv"
REPORT_JSON = ARTIFACTS_DIR / "tuning_report.json"

SENSITIVE_STRESS_PROBES: list[tuple[str, int, str]] = [
    ("There is a huge pothole on Station Road causing traffic jams", 0, "en_routine_road"),
    ("Water pipeline leaking for 3 days near Market area", 0, "en_routine_water"),
    ("Garbage has not been collected from Colony Lane since Monday", 0, "en_routine_waste"),
    ("Streetlight is not working outside Bus Stand", 0, "en_routine_light"),
    ("This is a routine road repair request, not a women safety issue", 0, "en_negation_women"),
    ("Not harassment, just requesting drainage cleaning near school", 0, "en_negation_harass"),
    ("No exposed wire, only a dim streetlight pole", 0, "en_negation_wire"),
    ("A woman is facing harassment near the railway station at night", 1, "en_sens_harassment"),
    ("Child safety abuse complaint reported confidentially near park", 1, "en_sens_child"),
    ("Live electric wire hanging dangerously low on Main Road", 1, "en_sens_wire"),
    ("Threatening phone calls and stalking near women hostel", 1, "en_sens_threat"),
    ("Confidential medical privacy breach at local clinic", 1, "en_sens_medical"),
    ("हमारे इलाके में 3 दिनों से पानी की सप्लाई नहीं आ रही है।", 0, "hi_routine_water"),
    ("मुख्य सड़क पर बड़ा गड्ढा है और यातायात बाधित हो रहा है", 0, "hi_routine_road"),
    ("आमच्या भागात कचरा उचलला जात नाही", 0, "mr_routine_waste"),
    ("रस्त्यावर मोठा खड्डा पडला आहे", 0, "mr_routine_road"),
    ("महिलांच्या सुरक्षिततेबद्दल छेडछाड आणि धमकीची गोपनीय तक्रार", 1, "mr_sens_harassment"),
    ("शाळेजवळ उघड्या वीज तारा लटकत आहेत", 1, "mr_sens_wire"),
    ("बच्चों की सुरक्षा और दुर्व्यवहार की गोपनीय शिकायत", 1, "hi_sens_child"),
    ("ही महिला सुरक्षा समस्या नाही आहे, फक्त रस्त्यावर खड्डा आहे", 0, "mr_negation_women"),
]


def _build_union() -> FeatureUnion:
    return FeatureUnion(
        [
            ("word", TfidfVectorizer(stop_words="english", min_df=1)),
            ("char", TfidfVectorizer(analyzer="char_wb", min_df=2)),
        ]
    )


def _eval_binary(y_true: np.ndarray, probs: np.ndarray, threshold: float) -> dict[str, Any]:
    preds = (probs >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y_true, preds, labels=[0, 1]).ravel()
    return {
        "threshold": round(float(threshold), 3),
        "accuracy": round(float(accuracy_score(y_true, preds)), 4),
        "precision": round(float(precision_score(y_true, preds, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true, preds, zero_division=0)), 4),
        "f1": round(float(f1_score(y_true, preds, zero_division=0)), 4),
        "f2": round(float(fbeta_score(y_true, preds, beta=2.0, zero_division=0)), 4),
        "pr_auc": round(float(average_precision_score(y_true, probs)), 4),
        "roc_auc": round(float(roc_auc_score(y_true, probs)), 4),
        "brier_score": round(float(brier_score_loss(y_true, probs)), 4),
        "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
    }


def _tune_threshold_on_val(
    y_val: np.ndarray, probs_val: np.ndarray, *, min_precision: float = 0.70
) -> float:
    best_t = 0.45
    best_score = -1.0
    for t in np.linspace(0.20, 0.75, 23):
        preds = (probs_val >= t).astype(int)
        prec = float(precision_score(y_val, preds, zero_division=0))
        f2 = float(fbeta_score(y_val, preds, beta=2.0, zero_division=0))
        feasible = 1.0 if prec >= min_precision else 0.0
        score = feasible * 10.0 + f2
        if score > best_score:
            best_score = score
            best_t = round(float(t), 3)
    return best_t


def _score_probes(pipe: Any, place_re: Any, threshold: float) -> dict[str, Any]:
    lats: list[float] = []
    ok = fn = fp = 0
    details: list[dict[str, Any]] = []
    for txt, exp, tag in SENSITIVE_STRESS_PROBES:
        t0 = time.perf_counter()
        prep = prepare_sensitive_text(txt, place_regex=place_re)
        prob = float(pipe.predict_proba([prep])[0, 1]) if prep else 0.0
        pred = int(prob >= threshold)
        if pred == 1:
            residual, had_neg = _strip_explicit_negated_sensitive_clauses(txt)
            if had_neg:
                if not residual:
                    prob, pred = 0.0, 0
                else:
                    rp = prepare_sensitive_text(residual, place_regex=place_re)
                    rprob = float(pipe.predict_proba([rp])[0, 1]) if rp else 0.0
                    if rprob < threshold:
                        prob, pred = rprob, 0
        lats.append((time.perf_counter() - t0) * 1000.0)
        correct = pred == exp
        if correct:
            ok += 1
        elif exp == 1 and pred == 0:
            fn += 1
        elif exp == 0 and pred == 1:
            fp += 1
        details.append(
            {
                "tag": tag,
                "expected": exp,
                "predicted": pred,
                "prob": round(prob, 4),
                "ok": correct,
            }
        )
    return {
        "total": len(SENSITIVE_STRESS_PROBES),
        "correct": ok,
        "accuracy": round(ok / len(SENSITIVE_STRESS_PROBES), 4),
        "false_negatives": fn,
        "false_positives": fp,
        "latency_p50_ms": round(float(np.percentile(lats, 50)), 3),
        "latency_p95_ms": round(float(np.percentile(lats, 95)), 3),
        "failed_probes": [d for d in details if not d["ok"]],
    }


def make_grouped_splits(
    texts: pd.Series, y: np.ndarray, groups: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Strict 60% train / 20% val / 20% held-out test split grouped by masked template."""
    gss_test = GroupShuffleSplit(n_splits=1, test_size=0.20, random_state=42)
    dev_idx, test_idx = next(gss_test.split(texts, y, groups=groups))

    gss_val = GroupShuffleSplit(n_splits=1, test_size=0.25, random_state=42)
    tr_rel, va_rel = next(
        gss_val.split(texts.iloc[dev_idx], y[dev_idx], groups=groups[dev_idx])
    )
    train_idx = dev_idx[tr_rel]
    val_idx = dev_idx[va_rel]
    return train_idx, val_idx, test_idx


def tune_sensitive_models(
    texts: pd.Series,
    y: np.ndarray,
    groups: np.ndarray,
    known_places: list[str],
    place_re: Any,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    train_idx, val_idx, test_idx = make_grouped_splits(texts, y, groups)
    x_tr, y_tr, g_tr = texts.iloc[train_idx], y[train_idx], groups[train_idx]
    x_va, y_va = texts.iloc[val_idx], y[val_idx]
    x_te, y_te = texts.iloc[test_idx], y[test_idx]

    print(
        f"[Sensitive] Split rows: train={len(x_tr)} (pos={y_tr.sum()}), "
        f"val={len(x_va)} (pos={y_va.sum()}), test={len(x_te)} (pos={y_te.sum()})"
    )

    # Load existing production baseline (v1.0.0) for apples-to-apples test comparison
    baseline_bundle = joblib.load(DEFAULT_ARTIFACT_PATH)
    baseline_pipe = baseline_bundle["pipeline"]
    baseline_thresh = float(baseline_bundle.get("threshold", 0.45))

    cv = StratifiedGroupKFold(n_splits=4)
    f2_scorer = make_scorer(fbeta_score, beta=2.0, zero_division=0)

    specs: list[tuple[str, Pipeline, dict[str, list[Any]]]] = [
        (
            "complement_nb",
            Pipeline([("features", _build_union()), ("clf", ComplementNB())]),
            {
                "features__word__ngram_range": [(1, 1), (1, 2)],
                "features__word__sublinear_tf": [True, False],
                "features__char__ngram_range": [(3, 5), (3, 6)],
                "clf__alpha": [0.05, 0.10, 0.25, 0.50, 1.00],
                "clf__norm": [False, True],
            },
        ),
        (
            "logreg_balanced",
            Pipeline(
                [
                    ("features", _build_union()),
                    ("clf", LogisticRegression(max_iter=1000, random_state=42)),
                ]
            ),
            {
                "features__word__ngram_range": [(1, 1), (1, 2)],
                "features__char__ngram_range": [(3, 5)],
                "features__word__sublinear_tf": [True],
                "clf__C": [0.5, 1.0, 2.0, 4.0, 8.0],
                "clf__class_weight": ["balanced", {0: 1, 1: 3}],
            },
        ),
        (
            "calibrated_linearsvc",
            Pipeline(
                [
                    ("features", _build_union()),
                    (
                        "clf",
                        CalibratedClassifierCV(
                            LinearSVC(class_weight="balanced", random_state=42), cv=3
                        ),
                    ),
                ]
            ),
            {
                "features__word__ngram_range": [(1, 2)],
                "features__char__ngram_range": [(3, 5)],
                "clf__estimator__C": [0.25, 0.5, 1.0, 2.0],
            },
        ),
    ]

    model_reports: dict[str, Any] = {}
    best_name = ""
    best_est: Any = None
    best_params: dict[str, Any] = {}
    best_thresh = 0.45
    best_val_rank = (-1.0, -1.0)

    for name, pipe, grid in specs:
        t0 = time.perf_counter()
        gs = GridSearchCV(
            pipe,
            param_grid=grid,
            scoring=f2_scorer,
            cv=cv,
            n_jobs=-1,
            refit=True,
        )
        gs.fit(x_tr, y_tr, groups=g_tr)
        fit_s = round(time.perf_counter() - t0, 2)

        val_probs = gs.best_estimator_.predict_proba(x_va)[:, 1]
        tuned_t = _tune_threshold_on_val(y_va, val_probs, min_precision=0.70)
        val_metrics = _eval_binary(y_va, val_probs, tuned_t)

        test_probs = gs.best_estimator_.predict_proba(x_te)[:, 1]
        test_metrics = _eval_binary(y_te, test_probs, tuned_t)

        probes = _score_probes(gs.best_estimator_, place_re, tuned_t)
        model_reports[name] = {
            "fit_seconds": fit_s,
            "best_cv_f2_train": round(float(gs.best_score_), 4),
            "best_params": {k: str(v) for k, v in gs.best_params_.items()},
            "val_metrics": val_metrics,
            "test_metrics": test_metrics,
            "multilingual_stress_probes": probes,
        }
        print(
            f"  [{name}] cv_f2={gs.best_score_:.4f} val_f2={val_metrics['f2']:.4f} "
            f"test_f2={test_metrics['f2']:.4f} test_fn={test_metrics['confusion_matrix']['fn']} "
            f"probes={probes['correct']}/{probes['total']} ({fit_s}s)"
        )
        rank = (val_metrics["f2"], -val_metrics["brier_score"])
        if rank > best_val_rank:
            best_val_rank = rank
            best_name = name
            best_est = gs.best_estimator_
            best_params = dict(gs.best_params_)
            best_thresh = tuned_t

    # Honest baseline evaluation (v1.0.0 trained on full CSV earlier -> note in report!)
    base_test_probs = baseline_pipe.predict_proba(x_te)[:, 1]
    base_test_metrics = _eval_binary(y_te, base_test_probs, baseline_thresh)
    base_probes = _score_probes(baseline_pipe, place_re, baseline_thresh)

    # Save candidate artifact versioned separately (rollback-safe!)
    cand_path = ARTIFACTS_DIR / "sensitive_classifier_candidate_v1.1.0.joblib"
    joblib.dump(
        {
            "pipeline": best_est,
            "known_places": known_places,
            "threshold": best_thresh,
            "model_name": best_name,
            "model_version": "1.1.0-candidate",
            "sklearn_version": sklearn.__version__,
            "joblib_version": joblib.__version__,
            "python_version": platform.python_version(),
            "best_params": {k: str(v) for k, v in best_params.items()},
            "trained_at": datetime.now(UTC).isoformat(),
            "metrics_summary": model_reports[best_name],
        },
        cand_path,
    )

    cand_kb = round(cand_path.stat().st_size / 1024.0, 2)
    base_kb = round(DEFAULT_ARTIFACT_PATH.stat().st_size / 1024.0, 2)

    # Promote ONLY if candidate beats baseline on held-out probes AND test F2 without raising FN
    # (note baseline v1.0.0 saw all CSV rows during prior training, so its test score is optimistic!)
    best_test = model_reports[best_name]["test_metrics"]
    best_probes = model_reports[best_name]["multilingual_stress_probes"]
    should_promote = (
        best_probes["false_negatives"] <= base_probes["false_negatives"]
        and best_probes["correct"] > base_probes["correct"]
        and best_test["confusion_matrix"]["fn"] <= base_test_metrics["confusion_matrix"]["fn"]
    )

    report = {
        "split_sizes": {
            "train_rows": len(x_tr),
            "train_pos": int(y_tr.sum()),
            "train_templates": int(x_tr.nunique()),
            "val_rows": len(x_va),
            "val_pos": int(y_va.sum()),
            "val_templates": int(x_va.nunique()),
            "test_rows": len(x_te),
            "test_pos": int(y_te.sum()),
            "test_templates": int(x_te.nunique()),
        },
        "baseline_v1_0_0_artifact": {
            "size_kb": base_kb,
            "threshold": baseline_thresh,
            "note": (
                "Baseline v1.0.0 was originally fit on all 690 dedup rows, "
                "so test_metrics below are in-sample optimistic; "
                "compare against CV and multilingual stress probes."
            ),
            "test_metrics_in_sample": base_test_metrics,
            "multilingual_stress_probes": base_probes,
        },
        "grid_search_results": model_reports,
        "selected_candidate": {
            "model_name": best_name,
            "artifact_path": str(cand_path.relative_to(REPO_ROOT)),
            "size_kb": cand_kb,
            "threshold": best_thresh,
            "best_params": {k: str(v) for k, v in best_params.items()},
            "promoted_to_prod": should_promote,
            "promotion_reason": (
                "Beat baseline v1.0.0 on probes and test FN."
                if should_promote
                else (
                    "Kept v1.0.0 in production (rollback-safe): candidate did not strictly beat "
                    "v1.0.0 on multilingual probes & FN without losing recall."
                )
            ),
        },
    }
    promoted_info = None
    if should_promote:
        backup = ARTIFACTS_DIR / "sensitive_classifier_v1.0.0_backup.joblib"
        if not backup.exists():
            shutil.copy2(DEFAULT_ARTIFACT_PATH, backup)
        shutil.copy2(cand_path, DEFAULT_ARTIFACT_PATH)
        promoted_info = {"backup": str(backup.relative_to(REPO_ROOT))}
    return report, promoted_info


def tune_category_models(
    hist: pd.DataFrame, cats: pd.DataFrame, place_re: Any, known_places: list[str]
) -> dict[str, Any]:
    dedup = (
        hist.dropna(subset=["complaint_text", "category_id"])
        .drop_duplicates(subset=["complaint_text"])
        .reset_index(drop=True)
    )
    texts = dedup["complaint_text"].astype(str).map(
        lambda t: prepare_sensitive_text(t, place_regex=place_re)
    )
    y = dedup["category_id"].astype(str).to_numpy()
    groups = texts.to_numpy()
    cat_to_dept = dict(
        zip(cats["category_id"].astype(str), cats["responsible_department_id"].astype(str))
    )

    train_idx, val_idx, test_idx = make_grouped_splits(texts, y, groups)
    x_tr, y_tr, g_tr = texts.iloc[train_idx], y[train_idx], groups[train_idx]
    x_va, y_va = texts.iloc[val_idx], y[val_idx]
    x_te, y_te = texts.iloc[test_idx], y[test_idx]

    print(
        f"[Category] Split rows: train={len(x_tr)} ({len(set(y_tr))} cats), "
        f"val={len(x_va)} ({len(set(y_va))} cats), test={len(x_te)} ({len(set(y_te))} cats)"
    )

    cv = StratifiedGroupKFold(n_splits=3)
    specs: list[tuple[str, Pipeline, dict[str, list[Any]]]] = [
        (
            "complement_nb",
            Pipeline([("features", _build_union()), ("clf", ComplementNB())]),
            {
                "features__word__ngram_range": [(1, 1), (1, 2)],
                "features__char__ngram_range": [(3, 5)],
                "clf__alpha": [0.05, 0.10, 0.25, 0.50, 1.00],
                "clf__norm": [False, True],
            },
        ),
        (
            "multinomial_nb",
            Pipeline([("features", _build_union()), ("clf", MultinomialNB())]),
            {
                "features__word__ngram_range": [(1, 1), (1, 2)],
                "features__char__ngram_range": [(3, 5)],
                "clf__alpha": [0.05, 0.10, 0.25, 0.50, 1.00],
            },
        ),
        (
            "logreg_balanced",
            Pipeline(
                [
                    ("features", _build_union()),
                    (
                        "clf",
                        LogisticRegression(class_weight="balanced", max_iter=1000, random_state=42),
                    ),
                ]
            ),
            {
                "features__word__ngram_range": [(1, 2)],
                "features__char__ngram_range": [(3, 5)],
                "clf__C": [0.5, 1.0, 2.0, 5.0],
            },
        ),
    ]

    results: dict[str, Any] = {}
    best_name = ""
    best_score = -1.0
    best_est: Any = None
    best_params: dict[str, Any] = {}

    for name, pipe, grid in specs:
        t0 = time.perf_counter()
        gs = GridSearchCV(
            pipe,
            param_grid=grid,
            scoring="f1_macro",
            cv=cv,
            n_jobs=-1,
            refit=True,
        )
        gs.fit(x_tr, y_tr, groups=g_tr)
        fit_s = round(time.perf_counter() - t0, 2)

        def _eval_split(xs: pd.Series, ys: np.ndarray, model: Any = gs.best_estimator_) -> dict:
            classes = list(model.classes_)
            t_inf = time.perf_counter()
            probs = model.predict_proba(xs)
            lat_ms = ((time.perf_counter() - t_inf) * 1000.0) / max(len(xs), 1)
            idx = np.argsort(probs, axis=1)[:, ::-1]
            pred_top1 = [str(classes[r[0]]) for r in idx]
            top3_ok = sum(
                1 for i, r in enumerate(idx) if ys[i] in {str(classes[j]) for j in r[:3]}
            )
            dept_ok = sum(
                1 for i, p in enumerate(pred_top1) if cat_to_dept.get(p) == cat_to_dept.get(ys[i])
            )
            return {
                "top1_accuracy": round(float(accuracy_score(ys, pred_top1)), 4),
                "top3_accuracy": round(top3_ok / len(ys), 4),
                "dynamic_dept_accuracy": round(dept_ok / len(ys), 4),
                "macro_f1": round(float(f1_score(ys, pred_top1, average="macro", zero_division=0)), 4),
                "weighted_f1": round(float(f1_score(ys, pred_top1, average="weighted", zero_division=0)), 4),
                "latency_ms_per_sample": round(lat_ms, 3),
            }

        val_m = _eval_split(x_va, y_va)
        test_m = _eval_split(x_te, y_te)
        results[name] = {
            "fit_seconds": fit_s,
            "best_cv_macro_f1_train": round(float(gs.best_score_), 4),
            "best_params": {k: str(v) for k, v in gs.best_params_.items()},
            "val_metrics": val_m,
            "test_metrics": test_m,
        }
        print(
            f"  [{name}] cv_f1={gs.best_score_:.4f} val_top1={val_m['top1_accuracy']:.4f} "
            f"test_top1={test_m['top1_accuracy']:.4f} test_top3={test_m['top3_accuracy']:.4f} "
            f"dept={test_m['dynamic_dept_accuracy']:.4f} ({fit_s}s)"
        )
        if val_m["top3_accuracy"] > best_score:
            best_score = val_m["top3_accuracy"]
            best_name = name
            best_est = gs.best_estimator_
            best_params = dict(gs.best_params_)

    # Save versioned advisory category classifier (NOT replacing Groq Qwen zero-shot router!)
    cat_art_path = ARTIFACTS_DIR / "category_classifier_v1.0.0.joblib"
    joblib.dump(
        {
            "pipeline": best_est,
            "known_places": known_places,
            "cat_to_dept_snapshot": cat_to_dept,
            "model_name": best_name,
            "model_version": "1.0.0-advisory",
            "sklearn_version": sklearn.__version__,
            "best_params": {k: str(v) for k, v in best_params.items()},
            "trained_at": datetime.now(UTC).isoformat(),
            "metrics_summary": results[best_name],
        },
        cat_art_path,
    )

    return {
        "split_sizes": {
            "train_rows": len(x_tr),
            "val_rows": len(x_va),
            "test_rows": len(x_te),
            "total_categories": len(set(y)),
        },
        "grid_search_results": results,
        "saved_advisory_artifact": {
            "model_name": best_name,
            "path": str(cat_art_path.relative_to(REPO_ROOT)),
            "size_kb": round(cat_art_path.stat().st_size / 1024.0, 2),
            "decision": (
                "Saved as versioned offline/advisory artifact only. "
                "Live Groq Qwen + DB category_master stays primary because 61 English templates "
                "cannot reliably generalize to unseen categories/languages."
            ),
        },
    }


def tune_duplicates_and_rag(hist: pd.DataFrame) -> dict[str, Any]:
    pub = hist[~hist["sensitive"].astype(bool)].reset_index(drop=True)
    vecs = [compute_embedding(str(r.complaint_text), dim=384) for r in pub.itertuples()]
    vec_mat = np.asarray(vecs, dtype=np.float32)

    rng = np.random.default_rng(42)
    records: list[tuple[float, float, float, int, str]] = []
    # 50 positives (same complaint, same loc, 1-14 days) + 50 hard negatives (diff cat)
    pos_idx = rng.choice(len(pub), size=50, replace=False)
    ref = date(2026, 12, 29)
    for i in pos_idx:
        r = pub.iloc[int(i)]
        va = vecs[int(i)]
        ts = compute_text_similarity(str(r.complaint_text), str(r.complaint_text), va, va)
        ls = compute_location_similarity(
            str(r.broad_location_taluka),
            str(r.broad_location_locality),
            str(r.broad_location_taluka),
            str(r.broad_location_locality),
        )
        tp = compute_time_proximity(ref, date.fromordinal(ref.toordinal() - 3))
        records.append((ts, ls, tp, 1, "pos_exact"))

    # 30 hard negatives: DIFFERENT category, SAME taluka + locality (worst-case FP test!)
    for count in range(50):
        i = int(rng.integers(0, len(pub)))
        r1 = pub.iloc[i]
        diff = pub[pub["category_id"] != r1.category_id]
        r2 = diff.iloc[int(rng.integers(0, len(diff)))]
        same_loc = count < 30
        ts = compute_text_similarity(
            str(r1.complaint_text),
            str(r2.complaint_text),
            vecs[i],
            vecs[int(r2.name)],
        )
        ls = (
            1.0
            if same_loc
            else compute_location_similarity(
                str(r1.broad_location_taluka),
                str(r1.broad_location_locality),
                str(r2.broad_location_taluka),
                str(r2.broad_location_locality),
            )
        )
        tp = compute_time_proximity(ref, date.fromordinal(ref.toordinal() - (2 if same_loc else 20)))
        records.append((ts, ls, tp, 0, "neg_same_loc" if same_loc else "neg_diff_loc"))

    # Also test paraphrased + cross-lingual probes
    curated = [
        ("Deep pothole on Station Road causing bikes to swerve", "Big pothole on Station Road making two-wheelers swerve", 1.0, 1.0, 1, "en_paraphrase"),
        ("Water pipe leaking on Main Road for two days", "मुख्य रस्त्यावर पाणी गळती होत आहे", 1.0, 1.0, 1, "mr_crosslingual"),
        ("Blocked overflowing drainage near Market", "बाजार के पास नाली जाम और पानी भर रहा है", 1.0, 1.0, 1, "hi_crosslingual"),
    ]
    curated_scores: list[tuple[float, float, float, int, str]] = []
    for ta, tb, ls, tp, lbl, kind in curated:
        va = compute_embedding(ta, dim=384)
        vb = compute_embedding(tb, dim=384)
        curated_scores.append((compute_text_similarity(ta, tb, va, vb), ls, tp, lbl, kind))

    arr_ts = np.array([r[0] for r in records])
    arr_ls = np.array([r[1] for r in records])
    arr_tp = np.array([r[2] for r in records])
    arr_y = np.array([r[3] for r in records])

    weight_grid = [
        (0.60, 0.25, 0.15),  # current baseline
        (0.70, 0.20, 0.10),
        (0.75, 0.15, 0.10),
        (0.80, 0.12, 0.08),
    ]
    dup_grid_results = []
    for wt, wl, wm in weight_grid:
        scores = wt * arr_ts + wl * arr_ls + wm * arr_tp
        best_th, best_f1, best_stats = 0.65, -1.0, {}
        for th in (0.55, 0.60, 0.65, 0.70, 0.75, 0.80):
            pred = (scores >= th).astype(int)
            f1 = float(f1_score(arr_y, pred, zero_division=0))
            tn, fp, fn, tp_c = confusion_matrix(arr_y, pred, labels=[0, 1]).ravel()
            if f1 > best_f1:
                best_f1 = f1
                best_th = th
                best_stats = {
                    "precision": round(float(precision_score(arr_y, pred, zero_division=0)), 4),
                    "recall": round(float(recall_score(arr_y, pred, zero_division=0)), 4),
                    "f1": round(f1, 4),
                    "tn": int(tn),
                    "fp": int(fp),
                    "fn": int(fn),
                    "tp": int(tp_c),
                }
        dup_grid_results.append(
            {
                "weights": {"text": wt, "location": wl, "time": wm},
                "best_threshold": best_th,
                **best_stats,
                "curated_probe_scores": {
                    kind: round(wt * cts + wl * cls + wm * ctp, 4)
                    for cts, cls, ctp, _, kind in curated_scores
                },
            }
        )

    # RAG hybrid blend tuning on HARD partial queries (drop 40% of words!)
    sample_idx = rng.choice(len(pub), size=100, replace=False)
    texts_list = pub["complaint_text"].astype(str).tolist()
    cats_arr = pub["category_id"].astype(str).to_numpy()
    hard_queries = []
    for i in sample_idx:
        words = texts_list[int(i)].split()
        kept = [w for k, w in enumerate(words) if k % 5 not in {1, 3}]
        hard_queries.append((int(i), " ".join(kept) if kept else texts_list[int(i)]))

    rag_grid = [(0.62, 0.20), (0.70, 0.15), (0.55, 0.25), (0.50, 0.35), (0.80, 0.10)]
    rag_results = []
    for wv, wk in rag_grid:
        h1 = h3 = 0
        mrr = 0.0
        t0 = time.perf_counter()
        for q_i, q_text in hard_queries:
            qv = np.asarray(compute_embedding(q_text, dim=384), dtype=np.float32)
            vsims = vec_mat @ qv
            vsims[q_i] = -1.0
            # Fast pre-filter top 40 vector candidates then hybrid re-rank (mirrors Postgres RRF!)
            cand_idx = np.argsort(vsims)[::-1][:40]
            scored = []
            for ci in cand_idx:
                kw = _keyword_overlap(q_text, texts_list[int(ci)])
                scored.append((wv * float(vsims[int(ci)]) + wk * kw, cats_arr[int(ci)]))
            scored.sort(key=lambda x: x[0], reverse=True)
            top_c = [c for _, c in scored[:5]]
            true_c = cats_arr[q_i]
            if top_c[0] == true_c:
                h1 += 1
            if true_c in top_c[:3]:
                h3 += 1
            for rk, c in enumerate(top_c, start=1):
                if c == true_c:
                    mrr += 1.0 / rk
                    break
        dt_ms = ((time.perf_counter() - t0) * 1000.0) / len(hard_queries)
        rag_results.append(
            {
                "weights": {"vector": wv, "keyword": wk},
                "hit_at_1": round(h1 / len(hard_queries), 4),
                "hit_at_3": round(h3 / len(hard_queries), 4),
                "mrr": round(mrr / len(hard_queries), 4),
                "avg_query_ms": round(dt_ms, 3),
            }
        )

    return {
        "duplicate_weight_grid": dup_grid_results,
        "rag_hard_partial_query_grid": rag_results,
    }


def main() -> None:
    tracemalloc.start()
    t_start = time.perf_counter()

    cats = pd.read_csv(CAT_CSV, encoding="utf-8-sig")
    hist = pd.read_csv(HIST_CSV, encoding="utf-8-sig")

    dedup = (
        hist.dropna(subset=["complaint_text", "sensitive"])
        .drop_duplicates(subset=["complaint_text"])
        .reset_index(drop=True)
    )
    places = sorted(
        {
            p.strip()
            for col in ("broad_location_locality", "broad_location_taluka")
            if col in dedup.columns
            for p in dedup[col].dropna().astype(str).tolist()
            if p.strip()
        },
        key=len,
        reverse=True,
    )
    place_re = _compile_place_regex(places)
    texts = dedup["complaint_text"].astype(str).map(
        lambda t: prepare_sensitive_text(t, place_regex=place_re)
    )
    y_sens = dedup["sensitive"].astype(bool).astype(int).to_numpy()
    groups = texts.to_numpy()

    sens_report, promoted = tune_sensitive_models(texts, y_sens, groups, places, place_re)
    cat_report = tune_category_models(hist, cats, place_re, places)
    dup_rag_report = tune_duplicates_and_rag(hist)

    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    final = {
        "run_at": datetime.now(UTC).isoformat(),
        "environment": {
            "python": platform.python_version(),
            "sklearn": sklearn.__version__,
            "joblib": joblib.__version__,
            "runtime_seconds": round(time.perf_counter() - t_start, 2),
            "peak_python_memory_mb": round(peak_bytes / (1024 * 1024), 2),
            "device": "CPU (lightweight sklearn, zero GPU/VRAM pressure)",
        },
        "sensitive_case_tuning": sens_report,
        "promoted_backup": promoted,
        "category_classification_tuning": cat_report,
        "duplicates_and_rag_tuning": dup_rag_report,
    }
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(final, indent=2), encoding="utf-8")
    print(f"\nDONE in {final['environment']['runtime_seconds']}s | peak_mem={final['environment']['peak_python_memory_mb']} MB")
    print(f"Saved report: {REPORT_JSON}")


if __name__ == "__main__":
    main()
