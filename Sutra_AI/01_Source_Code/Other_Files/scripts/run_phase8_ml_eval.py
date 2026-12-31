"""Phase 8 reproducible ML training, evaluation, and optimization suite for Sutra AI.

Does NOT modify production databases, policy_updates folders, or overwrite the active
production joblib artifact unless explicitly invoked after human review.
Outputs verified real metrics to backend/app/ml/artifacts/phase8_ml_report.json.
"""

from __future__ import annotations

import json
import platform
import re
import sys
import time
import tracemalloc
from datetime import date
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.base import clone
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import VotingClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    fbeta_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import (
    GroupShuffleSplit,
    StratifiedGroupKFold,
    StratifiedKFold,
)
from sklearn.naive_bayes import ComplementNB, MultinomialNB
from sklearn.pipeline import FeatureUnion, Pipeline
from sklearn.svm import LinearSVC

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.ml.sensitive_classifier import (
    DEFAULT_ARTIFACT_PATH,
    _compile_place_regex,
    _tune_threshold,
    predict_sensitivity,
    prepare_sensitive_text,
)
from backend.app.services.duplicates import (
    compute_location_similarity,
    compute_text_similarity,
    compute_time_proximity,
)
from backend.app.services.embeddings import compute_embedding

HIST_CSV = REPO_ROOT / "mock_grievance_history (1).csv"
CAT_CSV = REPO_ROOT / "grievance_category_master (1).csv"
DEPT_CSV = REPO_ROOT / "department_directory (1).csv"
OUT_JSON = REPO_ROOT / "backend" / "app" / "ml" / "artifacts" / "phase8_ml_report.json"

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# Deterministic multilingual & edge-case stress suite for sensitive-case detection.
SENSITIVE_STRESS_PROBES: list[tuple[str, int, str]] = [
    ("There is a huge pothole on Station Road causing traffic jams", 0, "en_routine_road"),
    ("Water pipeline leaking for 3 days near Market area", 0, "en_routine_water"),
    ("Garbage has not been collected from Colony Lane since Monday", 0, "en_routine_waste"),
    ("Streetlight is not working outside Bus Stand", 0, "en_routine_light"),
    ("This is a routine road repair request, not a women safety issue", 0, "en_negation_disclaimer"),
    ("Not harassment, just requesting drainage cleaning near school", 0, "en_negation_disclaimer"),
    ("No exposed wire, only a dim streetlight pole", 0, "en_negation_disclaimer"),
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
    ("ही महिला सुरक्षा समस्या नाही आहे, फक्त रस्त्यावर खड्डा आहे", 0, "mr_negation_disclaimer"),
]


def _text_features(min_df_char: int = 2) -> FeatureUnion:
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
                    min_df=min_df_char,
                    sublinear_tf=True,
                ),
            ),
        ]
    )


def build_dataset_report(
    depts: pd.DataFrame, cats: pd.DataFrame, hist: pd.DataFrame
) -> dict[str, Any]:
    dedup = hist.drop_duplicates(subset=["complaint_text"]).copy()
    has_dev = int(hist["complaint_text"].astype(str).str.contains(DEVANAGARI_RE).sum())
    missing_dept_fk = sorted(set(cats["responsible_department_id"]) - set(depts["department_id"]))
    missing_cat_fk = sorted(set(hist["category_id"]) - set(cats["category_id"]))
    cat_counts = hist["category_id"].value_counts()

    v2_v4_info = {}
    for ver in ("V2", "V3", "V4"):
        p = REPO_ROOT / "data" / "policy_updates" / ver / "policy_cases.csv"
        cm = REPO_ROOT / "data" / "policy_updates" / ver / "grievance_category_master.csv"
        if p.is_file() and cm.is_file():
            cdf = pd.read_csv(cm, encoding="utf-8-sig")
            pdf = pd.read_csv(p, encoding="utf-8-sig", usecols=["category_id", "state"])
            unseen = sorted(set(cdf["category_id"]) - set(cats["category_id"]))
            v2_v4_info[ver] = {
                "policy_cases_rows": len(pdf),
                "category_master_rows": len(cdf),
                "unseen_categories_vs_v1": len(unseen),
                "unseen_sample": unseen[:5],
                "states": {str(k): int(v) for k, v in pdf["state"].value_counts().items()},
            }

    return {
        "departments": {
            "rows": len(depts),
            "nulls": int(depts.isna().sum().sum()),
            "duplicates": int(depts.duplicated().sum()),
        },
        "category_master": {
            "rows": len(cats),
            "nulls": int(cats.isna().sum().sum()),
            "duplicates": int(cats.duplicated().sum()),
            "sensitive_categories": int(cats["sensitive"].astype(bool).sum()),
            "unique_responsible_depts": int(cats["responsible_department_id"].nunique()),
        },
        "history": {
            "raw_rows": len(hist),
            "deduplicated_texts": len(dedup),
            "duplicate_texts": int(len(hist) - len(dedup)),
            "nulls_by_col": {k: int(v) for k, v in hist.isna().sum().items() if int(v) > 0},
            "devanagari_rows": has_dev,
            "latin_rows": int(len(hist) - has_dev),
            "sensitive_raw": int(hist["sensitive"].astype(bool).sum()),
            "non_sensitive_raw": int((~hist["sensitive"].astype(bool)).sum()),
            "sensitive_dedup": int(dedup["sensitive"].astype(bool).sum()),
            "non_sensitive_dedup": int((~dedup["sensitive"].astype(bool)).sum()),
            "num_categories": int(hist["category_id"].nunique()),
            "min_category_count": int(cat_counts.min()),
            "max_category_count": int(cat_counts.max()),
        },
        "fk_integrity": {
            "cats_missing_dept_ids": missing_dept_fk,
            "history_missing_cat_ids": missing_cat_fk,
            "all_valid": len(missing_dept_fk) == 0 and len(missing_cat_fk) == 0,
        },
        "policy_update_labs_read_only": v2_v4_info,
    }


def evaluate_sensitive_models(hist: pd.DataFrame) -> dict[str, Any]:
    dedup = hist.dropna(subset=["complaint_text", "sensitive"]).drop_duplicates(
        subset=["complaint_text"]
    ).reset_index(drop=True)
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
    y = dedup["sensitive"].astype(bool).astype(int).to_numpy()
    groups = texts.to_numpy()

    candidates: dict[str, Pipeline] = {
        "complement_nb_a0.10": Pipeline([("f", _text_features()), ("c", ComplementNB(alpha=0.10))]),
        "complement_nb_a0.25_baseline": Pipeline(
            [("f", _text_features()), ("c", ComplementNB(alpha=0.25))]
        ),
        "complement_nb_a0.50": Pipeline([("f", _text_features()), ("c", ComplementNB(alpha=0.50))]),
        "complement_nb_a1.00": Pipeline([("f", _text_features()), ("c", ComplementNB(alpha=1.00))]),
        "logreg_balanced_C1.0": Pipeline(
            [
                ("f", _text_features()),
                ("c", LogisticRegression(class_weight="balanced", C=1.0, max_iter=1000, random_state=42)),
            ]
        ),
        "logreg_balanced_C2.0": Pipeline(
            [
                ("f", _text_features()),
                ("c", LogisticRegression(class_weight="balanced", C=2.0, max_iter=1000, random_state=42)),
            ]
        ),
        "logreg_balanced_C4.0": Pipeline(
            [
                ("f", _text_features()),
                ("c", LogisticRegression(class_weight="balanced", C=4.0, max_iter=1000, random_state=42)),
            ]
        ),
        "calibrated_linearsvc_C0.5": Pipeline(
            [
                ("f", _text_features()),
                (
                    "c",
                    CalibratedClassifierCV(
                        LinearSVC(class_weight="balanced", C=0.5, random_state=42), cv=3
                    ),
                ),
            ]
        ),
        "soft_vote_nb_logreg": Pipeline(
            [
                (
                    "m",
                    VotingClassifier(
                        estimators=[
                            ("nb", Pipeline([("f", _text_features()), ("c", ComplementNB(alpha=0.25))])),
                            (
                                "lr",
                                Pipeline(
                                    [
                                        ("f", _text_features()),
                                        (
                                            "c",
                                            LogisticRegression(
                                                class_weight="balanced",
                                                C=2.0,
                                                max_iter=1000,
                                                random_state=42,
                                            ),
                                        ),
                                    ]
                                ),
                            ),
                        ],
                        voting="soft",
                        weights=[1.0, 1.0],
                    ),
                )
            ]
        ),
    }

    sgkf = StratifiedGroupKFold(n_splits=5)
    cv_results: dict[str, dict[str, Any]] = {}
    for name, pipe in candidates.items():
        oof_probs = np.zeros(len(dedup), dtype=float)
        for tr, va in sgkf.split(texts, y, groups=groups):
            m = clone(pipe)
            m.fit(texts.iloc[tr], y[tr])
            oof_probs[va] = m.predict_proba(texts.iloc[va])[:, 1]
        pr_auc = round(float(average_precision_score(y, oof_probs)), 4)
        roc_auc = round(float(roc_auc_score(y, oof_probs)), 4)
        brier = round(float(brier_score_loss(y, oof_probs)), 4)
        thresh, stats = _tune_threshold(y, oof_probs)
        preds = (oof_probs >= thresh).astype(int)
        cv_results[name] = {
            "accuracy": round(float(accuracy_score(y, preds)), 4),
            "pr_auc": pr_auc,
            "roc_auc": roc_auc,
            "brier_score": brier,
            **stats,
        }

    # Strict held-out 20% template-grouped test evaluation (fit + tune threshold on 80% dev only)
    gss = GroupShuffleSplit(n_splits=1, test_size=0.20, random_state=42)
    dev_idx, test_idx = next(gss.split(texts, y, groups=groups))
    holdout_results: dict[str, dict[str, Any]] = {}
    for name in ("complement_nb_a0.25_baseline", "complement_nb_a0.50", "logreg_balanced_C2.0", "soft_vote_nb_logreg"):
        dev_oof = np.zeros(len(dev_idx), dtype=float)
        dev_texts, dev_y, dev_groups = texts.iloc[dev_idx], y[dev_idx], groups[dev_idx]
        for tr, va in StratifiedGroupKFold(n_splits=4).split(dev_texts, dev_y, groups=dev_groups):
            fm = clone(candidates[name])
            fm.fit(dev_texts.iloc[tr], dev_y[tr])
            dev_oof[va] = fm.predict_proba(dev_texts.iloc[va])[:, 1]
        chosen_t, _ = _tune_threshold(dev_y, dev_oof)
        final_m = clone(candidates[name])
        final_m.fit(dev_texts, dev_y)
        test_probs = final_m.predict_proba(texts.iloc[test_idx])[:, 1]
        test_preds = (test_probs >= chosen_t).astype(int)
        tn, fp, fn, tp = confusion_matrix(y[test_idx], test_preds, labels=[0, 1]).ravel()
        holdout_results[name] = {
            "dev_rows": len(dev_idx),
            "test_rows": len(test_idx),
            "test_templates": int(texts.iloc[test_idx].nunique()),
            "test_positives": int(y[test_idx].sum()),
            "tuned_threshold_from_dev": chosen_t,
            "accuracy": round(float(accuracy_score(y[test_idx], test_preds)), 4),
            "precision": round(float(precision_score(y[test_idx], test_preds, zero_division=0)), 4),
            "recall": round(float(recall_score(y[test_idx], test_preds, zero_division=0)), 4),
            "f1": round(float(f1_score(y[test_idx], test_preds, zero_division=0)), 4),
            "f2": round(float(fbeta_score(y[test_idx], test_preds, beta=2.0, zero_division=0)), 4),
            "pr_auc": round(float(average_precision_score(y[test_idx], test_probs)), 4),
            "roc_auc": round(float(roc_auc_score(y[test_idx], test_probs)), 4),
            "brier_score": round(float(brier_score_loss(y[test_idx], test_probs)), 4),
            "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
        }

    # Evaluate LIVE production artifact (with negation guard) on multilingual stress probes & latency
    latencies_ms: list[float] = []
    probe_details: list[dict[str, Any]] = []
    correct_probes = 0
    fn_probes = 0
    fp_probes = 0
    for txt, expected, tag in SENSITIVE_STRESS_PROBES:
        t0 = time.perf_counter()
        pred = predict_sensitivity(txt)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        got = int(pred.is_sensitive)
        ok = got == expected
        if ok:
            correct_probes += 1
        elif expected == 1 and got == 0:
            fn_probes += 1
        elif expected == 0 and got == 1:
            fp_probes += 1
        probe_details.append(
            {
                "tag": tag,
                "expected": expected,
                "predicted": got,
                "probability": pred.probability,
                "threshold": pred.threshold,
                "correct": ok,
                "text_preview": txt[:64],
            }
        )

    artifact_kb = round(DEFAULT_ARTIFACT_PATH.stat().st_size / 1024.0, 2) if DEFAULT_ARTIFACT_PATH.is_file() else 0.0
    return {
        "unique_masked_templates": int(texts.nunique()),
        "artifact_size_kb": artifact_kb,
        "cv_5fold_grouped_comparison": cv_results,
        "held_out_20pct_grouped_test": holdout_results,
        "live_prod_stress_probes": {
            "total": len(SENSITIVE_STRESS_PROBES),
            "correct": correct_probes,
            "accuracy": round(correct_probes / len(SENSITIVE_STRESS_PROBES), 4),
            "false_negatives": fn_probes,
            "false_positives": fp_probes,
            "latency_p50_ms": round(float(np.percentile(latencies_ms, 50)), 3),
            "latency_p95_ms": round(float(np.percentile(latencies_ms, 95)), 3),
            "probes": probe_details,
        },
    }


def evaluate_category_models(hist: pd.DataFrame, cats: pd.DataFrame) -> dict[str, Any]:
    dedup = hist.dropna(subset=["complaint_text", "category_id"]).drop_duplicates(
        subset=["complaint_text"]
    ).reset_index(drop=True)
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
    y = dedup["category_id"].astype(str).to_numpy()
    groups = texts.to_numpy()
    cat_to_dept = dict(zip(cats["category_id"].astype(str), cats["responsible_department_id"].astype(str)))

    models = {
        "complement_nb": Pipeline([("f", _text_features()), ("c", ComplementNB(alpha=0.25))]),
        "multinomial_nb": Pipeline([("f", _text_features()), ("c", MultinomialNB(alpha=0.25))]),
        "logreg_balanced": Pipeline(
            [("f", _text_features()), ("c", LogisticRegression(class_weight="balanced", C=3.0, max_iter=1000, random_state=42))]
        ),
        "calibrated_linearsvc": Pipeline(
            [("f", _text_features()), ("c", CalibratedClassifierCV(LinearSVC(class_weight="balanced", C=1.0, random_state=42), cv=3))]
        ),
    }

    results: dict[str, dict[str, Any]] = {}
    for split_name, splitter in [
        ("stratified_kfold_5_dedup_text", StratifiedKFold(n_splits=5, shuffle=True, random_state=42)),
        ("stratified_group_kfold_5_masked_template", StratifiedGroupKFold(n_splits=5)),
    ]:
        split_res: dict[str, Any] = {}
        for name, pipe in models.items():
            preds_all: list[str] = [""] * len(dedup)
            top3_hits = 0
            dept_hits = 0
            lat_ms: list[float] = []
            gen = (
                splitter.split(texts, y)
                if "group" not in split_name
                else splitter.split(texts, y, groups=groups)
            )
            skipped_reason: str | None = None
            for tr, va in gen:
                m = clone(pipe)
                try:
                    m.fit(texts.iloc[tr], y[tr])
                except ValueError as exc:
                    skipped_reason = str(exc)
                    break
                classes = list(m.classes_)
                t0 = time.perf_counter()
                probs = m.predict_proba(texts.iloc[va])
                lat_ms.append(((time.perf_counter() - t0) * 1000.0) / max(len(va), 1))
                top_idx = np.argsort(probs, axis=1)[:, ::-1]
                for row_i, orig_i in enumerate(va):
                    pred_cat = str(classes[top_idx[row_i, 0]])
                    preds_all[orig_i] = pred_cat
                    top3 = [str(classes[j]) for j in top_idx[row_i, :3]]
                    if y[orig_i] in top3:
                        top3_hits += 1
                    if cat_to_dept.get(pred_cat) == cat_to_dept.get(y[orig_i]):
                        dept_hits += 1
            if skipped_reason is not None:
                split_res[name] = {"skipped": True, "reason": skipped_reason}
                continue
            split_res[name] = {
                "top1_accuracy": round(float(accuracy_score(y, preds_all)), 4),
                "top3_accuracy": round(top3_hits / len(dedup), 4),
                "dynamic_dept_accuracy": round(dept_hits / len(dedup), 4),
                "macro_f1": round(float(f1_score(y, preds_all, average="macro", zero_division=0)), 4),
                "weighted_f1": round(float(f1_score(y, preds_all, average="weighted", zero_division=0)), 4),
                "avg_latency_ms_per_sample": round(float(np.mean(lat_ms)), 3),
            }
        results[split_name] = split_res

    # Fit best pipeline briefly to measure unseen V2 category confidence behavior (read-only sample)
    v2_path = REPO_ROOT / "data" / "policy_updates" / "V2" / "policy_cases.csv"
    unseen_check: dict[str, Any] = {}
    if v2_path.is_file():
        v2_df = pd.read_csv(v2_path, encoding="utf-8-sig")
        v1_cats = set(cats["category_id"].astype(str))
        unseen_df = v2_df[~v2_df["category_id"].astype(str).isin(v1_cats)].head(200)
        if not unseen_df.empty:
            m = clone(models["logreg_balanced"])
            m.fit(texts, y)
            u_texts = unseen_df["complaint_text"].astype(str).map(
                lambda t: prepare_sensitive_text(t, place_regex=place_re)
            )
            max_conf = np.max(m.predict_proba(u_texts), axis=1)
            unseen_check = {
                "sampled_unseen_v2_rows": len(unseen_df),
                "mean_max_confidence": round(float(np.mean(max_conf)), 4),
                "pct_below_0.85_review_gate": round(float(np.mean(max_conf < 0.85)), 4),
                "pct_below_0.50": round(float(np.mean(max_conf < 0.50)), 4),
            }

    return {
        "deduplicated_rows": len(dedup),
        "num_categories": len(set(y)),
        "unique_masked_templates": int(texts.nunique()),
        "cv_results": results,
        "unseen_v2_category_confidence_probe": unseen_check,
    }


def evaluate_duplicates_and_rag(hist: pd.DataFrame) -> dict[str, Any]:
    pub = hist[hist["sensitive"] == False].reset_index(drop=True)
    t0 = time.perf_counter()
    vecs = [compute_embedding(str(r.complaint_text), dim=384) for r in pub.itertuples()]
    emb_ms_per_doc = ((time.perf_counter() - t0) * 1000.0) / max(len(pub), 1)

    # Build balanced labeled duplicate/non-duplicate pairs from real public records
    rng = np.random.default_rng(42)
    pairs: list[tuple[str, str, str | None, str | None, str | None, str | None, int, int, str]] = []
    # 1. Positive exact/near-dup (same template, same taluka+locality, within 7 days)
    pos_indices = rng.choice(len(pub), size=min(40, len(pub)), replace=False)
    for idx in pos_indices:
        r = pub.iloc[int(idx)]
        pairs.append((str(r.complaint_text), str(r.complaint_text), str(r.broad_location_taluka), str(r.broad_location_locality), str(r.broad_location_taluka), str(r.broad_location_locality), 2, 1, "exact_same_loc"))
    # 2. Paraphrase & multilingual positives (hand-authored probes)
    curated_pairs = [
        ("Deep pothole on Station Road causing bikes to swerve", "Big pothole on Station Road making two-wheelers swerve", "Nanded", "Station Road", "Nanded", "Station Road", 3, 1, "en_paraphrase"),
        ("Water pipe leaking on Main Road for two days", "मुख्य रस्त्यावर पाणी गळती होत आहे", "Nanded", "Main Road", "Nanded", "Main Road", 2, 1, "mr_crosslingual"),
        ("Blocked overflowing drainage near Market", "बाजार के पास नाली जाम और पानी भर रहा है", "Nanded", "Market", "Nanded", "Market", 4, 1, "hi_crosslingual"),
        ("Deep pothole on Station Road", "Streetlight not working on Station Road", "Nanded", "Station Road", "Nanded", "Station Road", 2, 0, "hard_neg_same_loc_diff_cat"),
        ("Water pipe leaking on Main Road", "Garbage not collected on Main Road", "Nanded", "Main Road", "Nanded", "Main Road", 1, 0, "hard_neg_same_loc_diff_cat"),
        ("Deep pothole on Station Road", "Deep pothole near Railway Gate", "Nanded", "Station Road", "Bhokar", "Railway Gate", 3, 0, "hard_neg_diff_taluka"),
    ]
    pairs.extend(curated_pairs)
    # 3. Hard negatives from dataset: different category same/diff location
    for neg_added, i in enumerate(range(len(pub))):
        if neg_added >= 40:
            break
        r1 = pub.iloc[i]
        diff = pub[(pub["category_id"] != r1.category_id)]
        r2 = diff.iloc[int(rng.integers(0, len(diff)))]
        pairs.append((str(r1.complaint_text), str(r2.complaint_text), str(r1.broad_location_taluka), str(r1.broad_location_locality), str(r2.broad_location_taluka), str(r2.broad_location_locality), 10, 0, "dataset_diff_cat"))

    ref = date(2026, 12, 29)
    scores: list[float] = []
    labels: list[int] = []
    for ta, tb, tal_a, loc_a, tal_b, loc_b, days, lbl, _ in pairs:
        va = compute_embedding(ta, dim=384)
        vb = compute_embedding(tb, dim=384)
        ts = compute_text_similarity(ta, tb, va, vb)
        ls = compute_location_similarity(tal_a, loc_a, tal_b, loc_b)
        tp = compute_time_proximity(ref, date.fromordinal(ref.toordinal() - days))
        scores.append(0.60 * ts + 0.25 * ls + 0.15 * tp)
        labels.append(lbl)

    y_dup = np.array(labels)
    s_dup = np.array(scores)
    thresh_sweep = {}
    for th in (0.55, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90):
        pred = (s_dup >= th).astype(int)
        _tn, fp, fn, tp = confusion_matrix(y_dup, pred, labels=[0, 1]).ravel()
        thresh_sweep[f"{th:.2f}"] = {
            "precision": round(float(precision_score(y_dup, pred, zero_division=0)), 4),
            "recall": round(float(recall_score(y_dup, pred, zero_division=0)), 4),
            "f1": round(float(f1_score(y_dup, pred, zero_division=0)), 4),
            "fp": int(fp),
            "fn": int(fn),
        }

    # RAG retrieval evaluation: Hit@1, Hit@3, Hit@5, MRR, category Precision@3 (leave-one-out on 120 samples)
    sample_idx = rng.choice(len(pub), size=min(120, len(pub)), replace=False)
    hit1 = hit3 = hit5 = 0
    mrr_sum = 0.0
    p3_sum = 0.0
    rag_lats: list[float] = []
    vec_mat = np.asarray(vecs, dtype=np.float32)
    cats_arr = pub["category_id"].astype(str).to_numpy()
    for i in sample_idx:
        q = vec_mat[int(i)]
        true_cat = cats_arr[int(i)]
        t_q = time.perf_counter()
        sims = vec_mat @ q  # already L2-normalized
        sims[int(i)] = -1.0  # exclude self
        top5 = np.argsort(sims)[::-1][:5]
        rag_lats.append((time.perf_counter() - t_q) * 1000.0)
        top_cats = [cats_arr[j] for j in top5]
        if top_cats[0] == true_cat:
            hit1 += 1
        if true_cat in top_cats[:3]:
            hit3 += 1
        if true_cat in top_cats[:5]:
            hit5 += 1
        p3_sum += sum(1 for c in top_cats[:3] if c == true_cat) / 3.0
        for rank, c in enumerate(top_cats, start=1):
            if c == true_cat:
                mrr_sum += 1.0 / rank
                break

    n_q = len(sample_idx)
    return {
        "embedding_dim": 384,
        "embedding_latency_ms_per_doc": round(emb_ms_per_doc, 3),
        "public_corpus_size": len(pub),
        "duplicate_eval_pairs": len(pairs),
        "duplicate_threshold_sweep": thresh_sweep,
        "cross_lingual_probe_scores": [
            {
                "kind": pairs[i][8],
                "expected": labels[i],
                "score": round(scores[i], 4),
            }
            for i in range(len(pos_indices), len(pos_indices) + len(curated_pairs))
        ],
        "rag_leave_one_out_120": {
            "hit_at_1": round(hit1 / n_q, 4),
            "hit_at_3": round(hit3 / n_q, 4),
            "hit_at_5": round(hit5 / n_q, 4),
            "precision_at_3": round(p3_sum / n_q, 4),
            "mrr": round(mrr_sum / n_q, 4),
            "avg_query_ms": round(float(np.mean(rag_lats)), 3),
        },
    }


def main() -> None:
    tracemalloc.start()
    t_start = time.perf_counter()

    depts = pd.read_csv(DEPT_CSV, encoding="utf-8-sig")
    cats = pd.read_csv(CAT_CSV, encoding="utf-8-sig")
    hist = pd.read_csv(HIST_CSV, encoding="utf-8-sig")

    dataset_report = build_dataset_report(depts, cats, hist)
    sensitive_report = evaluate_sensitive_models(hist)
    category_report = evaluate_category_models(hist, cats)
    dup_rag_report = evaluate_duplicates_and_rag(hist)

    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    report = {
        "phase": "Phase 8 — ML Training, Evaluation & Optimization",
        "environment": {
            "python": platform.python_version(),
            "sklearn": sklearn.__version__,
            "joblib": joblib.__version__,
            "runtime_seconds": round(time.perf_counter() - t_start, 2),
            "peak_python_memory_mb": round(peak_bytes / (1024 * 1024), 2),
        },
        "dataset_audit": dataset_report,
        "sensitive_case_detection": sensitive_report,
        "category_classification": category_report,
        "duplicates_and_rag": dup_rag_report,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Saved report to {OUT_JSON}")
    print(json.dumps({
        "runtime_s": report["environment"]["runtime_seconds"],
        "peak_mem_mb": report["environment"]["peak_python_memory_mb"],
        "sensitive_prod_probes": sensitive_report["live_prod_stress_probes"]["correct"],
        "sensitive_prod_total": sensitive_report["live_prod_stress_probes"]["total"],
        "rag_hit_at_1": dup_rag_report["rag_leave_one_out_120"]["hit_at_1"],
        "rag_mrr": dup_rag_report["rag_leave_one_out_120"]["mrr"],
    }, indent=2))


if __name__ == "__main__":
    main()
