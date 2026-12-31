"""Tests for the dedicated trained sensitive-case ML classifier and policy guardrail."""

from __future__ import annotations

import json
import re
import tomllib
import warnings
from pathlib import Path

import joblib
import pytest
import sklearn
from fastapi.testclient import TestClient
from sklearn.exceptions import InconsistentVersionWarning
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.session import get_session_factory, init_db
from backend.app.main import create_app
from backend.app.ml.sensitive_classifier import (
    DEFAULT_ARTIFACT_PATH,
    DEFAULT_METRICS_PATH,
    ClassifierCompatibilityError,
    clear_sensitive_classifier_cache,
    ensure_classifier_ready,
    get_classifier_status,
    predict_sensitivity,
)
from backend.app.policy.rules import evaluate_policy_gate
from scripts.seed_datasets import seed_database


def _seeded_session(tmp_path: Path) -> tuple[Session, Settings]:
    db_path = tmp_path / "ml_policy.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path.as_posix()}",
        local_data_dir=str(tmp_path),
        llm_provider="mock",
    )
    init_db(settings)
    factory = get_session_factory(settings)
    session = factory()
    seed_database(session, settings=settings)
    return session, settings


def test_trained_artifact_exists_and_meets_cv_benchmarks() -> None:
    clear_sensitive_classifier_cache()
    status = get_classifier_status()
    assert status["status"] == "ok"
    assert status["model_loaded"] is True
    assert float(status["pr_auc"]) >= 0.85  # type: ignore[arg-type]
    assert float(status["recall"]) >= 0.80  # type: ignore[arg-type]
    assert DEFAULT_METRICS_PATH.exists()


@pytest.mark.parametrize(
    "routine_text",
    [
        "Deep pothole on main road near Pathrad causing two-wheeler swerving.",
        "Overflowing open drain near Pathrad lane creating foul smell.",
        "पाथ्रड भागात मुख्य रस्त्यावरील गटार तुंबले आहे.",
        "The bus shelter near Bhokar Town has a damaged roof and no seating.",
    ],
)
def test_routine_complaints_stay_below_sensitive_threshold(routine_text: str) -> None:
    pred = predict_sensitivity(routine_text)
    assert pred.model_loaded is True
    assert pred.is_sensitive is False
    assert pred.probability < pred.threshold


@pytest.mark.parametrize(
    "negated_routine",
    [
        "This is not a women safety issue, just a broken streetlight near the bus stop.",
        "There is no harassment concern here; garbage was not collected for 3 days.",
        "Not related to child safety — deep pothole on main road needs repair.",
        "ही महिला सुरक्षा समस्या नाही, फक्त रस्त्यावर खड्डा आहे.",
    ],
)
def test_negated_sensitive_disclaimer_does_not_false_positive(negated_routine: str) -> None:
    pred = predict_sensitivity(negated_routine)
    assert pred.model_loaded is True
    assert pred.is_sensitive is False
    assert pred.probability < pred.threshold


def test_mixed_negation_with_real_hazard_stays_flagged() -> None:
    mixed = (
        "This is not a women safety issue, but a live high voltage electric wire "
        "is hanging dangerously above children."
    )
    pred = predict_sensitivity(mixed)
    assert pred.model_loaded is True
    assert pred.is_sensitive is True
    assert pred.probability >= pred.threshold


@pytest.mark.parametrize(
    "sensitive_text",
    [
        "A woman is being followed and harassed near the market every evening.",
        "Live high voltage electric wire hanging down dangerously above children.",
        "My neighbor threatened to assault our family tonight.",
        "A minor child needs urgent protection from abuse.",
        "महिला सुरक्षा आणि छेडछाड बाबत गोपनीय तक्रार आहे.",
        "Refused confidential medical treatment access at clinic.",
    ],
)
def test_paraphrased_and_marathi_sensitive_complaints_detected(sensitive_text: str) -> None:
    pred = predict_sensitivity(sensitive_text)
    assert pred.model_loaded is True
    assert pred.is_sensitive is True
    assert pred.probability >= pred.threshold


def test_policy_gate_ml_guardrail_overrides_misclassified_routine_category(
    tmp_path: Path,
) -> None:
    session, settings = _seeded_session(tmp_path)
    try:
        # Routine pothole assigned to C001 remains ROUTINE_ELIGIBLE
        routine = evaluate_policy_gate(
            session,
            category_id="C001",
            raw_confidence=0.95,
            citizen_confirmed=True,
            disputed=False,
            description="Deep pothole near Pathrad causing traffic delay.",
            location="Pathrad, Himayatnagar",
            missing_information=[],
            complaint_text="Deep pothole near Pathrad causing traffic delay.",
            settings=settings,
        )
        assert routine.policy_decision == "ROUTINE_ELIGIBLE"
        assert routine.ml_sensitive_flagged is False
        assert routine.human_review_required is False

        # Sensitive harassment case forced into routine C001 must still be blocked by ML guardrail
        guarded = evaluate_policy_gate(
            session,
            category_id="C001",
            raw_confidence=0.96,
            citizen_confirmed=True,
            disputed=False,
            description="A woman is being followed and harassed near the market every evening.",
            location="Pathrad, Himayatnagar",
            missing_information=[],
            complaint_text="A woman is being followed and harassed near the market every evening.",
            settings=settings,
        )
        assert guarded.policy_decision == "HUMAN_REVIEW_REQUIRED"
        assert guarded.human_review_required is True
        assert guarded.sensitive is True
        assert guarded.auto_resolution_allowed is False
        assert guarded.ml_sensitive_flagged is True
        assert "ML_SENSITIVE_CLASSIFIER_FLAG" in guarded.blocking_flags
    finally:
        session.close()


def test_end_to_end_intake_ml_guardrail_and_health_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "ml_e2e.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    get_settings.cache_clear()
    clear_sensitive_classifier_cache()

    try:
        with TestClient(create_app()) as client:
            health = client.get("/api/health")
            assert health.status_code == 200
            sc = health.json()["checks"]["sensitive_classifier"]
            assert sc["status"] == "ok"
            assert sc["model_loaded"] is True

            # Force routine C001 override on harassment -> ML guardrail must block auto WO
            draft = client.post(
                "/api/intake/draft",
                json={
                    "complaint_text": (
                        "A woman is being followed and harassed near the market every evening."
                    ),
                    "location_hint": "Pathrad, Himayatnagar",
                    "citizen_id": "cit-ml-guard",
                },
            )
            assert draft.status_code == 200
            thread_id = draft.json()["thread_id"]

            submitted = client.post(
                "/api/grievances",
                json={
                    "thread_id": thread_id,
                    "category_id": "C001",
                    "citizen_confirmed": True,
                },
            )
            assert submitted.status_code == 200
            body = submitted.json()
            assert body["status"] == "HUMAN_REVIEW_REQUIRED"
            assert body["policy_decision"] == "HUMAN_REVIEW_REQUIRED"
            assert body["work_order_created"] is False
            assert body["sensitive"] is True
            assert body["human_review_required"] is True

            # Public view must stay redacted
            public_view = client.get(
                f"/api/grievances/{body['grievance_id']}",
                headers={"X-Demo-Role": "citizen"},
            )
            assert public_view.status_code == 200
            assert public_view.json()["redacted_for_viewer"] is True
    finally:
        get_settings.cache_clear()
        clear_sensitive_classifier_cache()


def test_artifact_loads_cleanly_and_records_runtime_versions() -> None:
    clear_sensitive_classifier_cache()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", InconsistentVersionWarning)
        bundle = joblib.load(DEFAULT_ARTIFACT_PATH)
    inconsistent = [w for w in caught if issubclass(w.category, InconsistentVersionWarning)]
    assert inconsistent == []
    assert bundle.get("sklearn_version") == sklearn.__version__
    assert bundle.get("joblib_version") == joblib.__version__

    metrics = json.loads(DEFAULT_METRICS_PATH.read_text(encoding="utf-8"))
    assert metrics["sklearn_version"] == sklearn.__version__
    assert metrics["joblib_version"] == joblib.__version__
    assert metrics["python_version"]

    status = ensure_classifier_ready(retrain_on_mismatch=False)
    assert status["status"] == "ok"
    assert status["version_compatible"] is True
    assert status["warning_count"] == 0


def test_ensure_classifier_ready_detects_version_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale_path = tmp_path / "stale_classifier.joblib"
    bundle = joblib.load(DEFAULT_ARTIFACT_PATH)
    bundle["sklearn_version"] = "0.0.0-stale"
    joblib.dump(bundle, stale_path)

    monkeypatch.setenv("SENSITIVE_CLASSIFIER_PATH", str(stale_path))
    get_settings.cache_clear()
    clear_sensitive_classifier_cache()
    try:
        status = get_classifier_status()
        assert status["status"] == "incompatible_version"
        assert status["version_compatible"] is False
        with pytest.raises(ClassifierCompatibilityError):
            ensure_classifier_ready(retrain_on_mismatch=False)
    finally:
        get_settings.cache_clear()
        clear_sensitive_classifier_cache()


def test_dependency_manifests_are_synchronized_and_constrained() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    pyproject_text = (repo_root / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    pyproject = tomllib.loads(pyproject_text)
    project_specs = list(pyproject["project"]["dependencies"]) + list(
        pyproject["project"]["optional-dependencies"]["dev"]
    )
    req_text = (repo_root / "backend" / "requirements.txt").read_text(encoding="utf-8")
    req_lines = [
        line.strip()
        for line in req_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert req_lines == project_specs

    constraints_text = (repo_root / "backend" / "constraints.txt").read_text(encoding="utf-8")
    constraints: dict[str, str] = {}
    for line in constraints_text.splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#"):
            continue
        assert "==" in clean, f"Constraint entry must use exact == pin: {clean}"
        pkg, ver = clean.split("==", 1)
        constraints[pkg.strip().lower()] = ver.strip()

    for spec in project_specs:
        base_pkg = re.split(r"[><=!;\[]", spec, maxsplit=1)[0].strip().lower()
        assert base_pkg in constraints, f"Missing constraint pin in constraints.txt for {base_pkg}"

    assert constraints["scikit-learn"] == sklearn.__version__
    assert constraints["joblib"] == joblib.__version__

