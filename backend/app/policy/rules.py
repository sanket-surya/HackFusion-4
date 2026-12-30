"""Deterministic policy gate reading policy flags strictly from category_master DB."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.db.models import CategoryMaster
from backend.app.ml.sensitive_classifier import predict_sensitivity_any
from backend.app.policy.confidence import evaluate_confidence
from backend.app.schemas.policy import PolicyEvaluationResult

CRITICAL_MISSING_KEYS = {"description", "category_id", "location"}


def evaluate_policy_gate(
    session: Session,
    *,
    category_id: str | None,
    raw_confidence: Any,
    citizen_confirmed: bool,
    disputed: bool,
    description: str | None,
    location: str | None,
    missing_information: list[str] | None,
    complaint_text: str | None = None,
    edited_description: str | None = None,
    taluka: str | None = None,
    local_require_review: bool = False,
    settings: Settings | None = None,
) -> PolicyEvaluationResult:
    """Evaluate deterministic safety and policy rules against DB category_master.

    Never hard-codes sensitive category IDs; always reads CategoryMaster from DB.
    High confidence cannot override sensitive, identity-hiding, disputed,
    ML sensitive-case guardrail, or missing-information rules.
    """
    confidence, confidence_level = evaluate_confidence(raw_confidence)
    blocking_flags: list[str] = []
    reasons: list[str] = []

    ml_flagged = False
    ml_prob: float | None = None
    ml_thresh = 0.5
    ml_model_name = "unavailable"
    if (complaint_text or "").strip() or (edited_description or "").strip():
        ml_pred = predict_sensitivity_any(complaint_text, edited_description, settings=settings)
        if ml_pred.model_loaded:
            ml_flagged = ml_pred.is_sensitive
            ml_prob = ml_pred.probability
            ml_thresh = ml_pred.threshold
            ml_model_name = ml_pred.model_name

    category: CategoryMaster | None = None
    if category_id:
        category = session.get(CategoryMaster, category_id)

    if category is None:
        blocking_flags.append("UNKNOWN_CATEGORY")
        reasons.append("Selected category was not found in database category_master.")
        if ml_flagged and ml_prob is not None:
            blocking_flags.append("ML_SENSITIVE_CLASSIFIER_FLAG")
            reasons.append(
                f"Trained sensitive-case classifier also flagged safety risk "
                f"(p={ml_prob:.2f} >= {ml_thresh:.2f}, model={ml_model_name})."
            )
        return PolicyEvaluationResult(
            policy_decision="HUMAN_REVIEW_REQUIRED",
            policy_reason=" ".join(reasons),
            human_review_required=True,
            sensitive=ml_flagged,
            identity_hiding=ml_flagged,
            auto_resolution_allowed=False,
            blocking_flags=blocking_flags,
            confidence=confidence,
            confidence_level=confidence_level,
            ml_sensitive_flagged=ml_flagged,
            ml_sensitive_probability=ml_prob,
        )

    sensitive = bool(category.sensitive)
    identity_hiding = bool(category.identity_hiding)
    auto_resolution_allowed = bool(category.auto_resolution_allowed)

    # 1. Sensitive & identity-hiding flags from category_master
    if sensitive:
        blocking_flags.append("SENSITIVE_CATEGORY")
        reasons.append(
            f"Category {category.category_id} ({category.subcategory}) has sensitive=True "
            "in category_master."
        )
    if identity_hiding:
        blocking_flags.append("IDENTITY_HIDING_CATEGORY")
        reasons.append(
            f"Category {category.category_id} has identity_hiding=True in category_master."
        )
    if not auto_resolution_allowed:
        blocking_flags.append("AUTO_RESOLUTION_DISABLED")
        reasons.append("category_master sets auto_resolution_allowed=False.")

    # 1b. Dedicated trained ML sensitive-case guardrail (catches misclassified routine categories)
    if ml_flagged and ml_prob is not None:
        blocking_flags.append("ML_SENSITIVE_CLASSIFIER_FLAG")
        if not sensitive:
            sensitive = True
            auto_resolution_allowed = False
            reasons.append(
                f"Trained sensitive-case classifier ({ml_model_name}) flagged potential protected "
                f"content (p={ml_prob:.2f} >= {ml_thresh:.2f}); routing to mandatory human review."
            )

    # 2. Confidence threshold enforcement
    if confidence_level in {"LOW", "INVALID"}:
        blocking_flags.append(f"CONFIDENCE_{confidence_level}")
        reasons.append(
            f"Confidence level is {confidence_level} ({confidence}), below routine threshold."
        )

    # 3. Disputed case enforcement
    if disputed:
        blocking_flags.append("DISPUTED_CASE")
        reasons.append("Grievance is marked as disputed and requires officer review.")

    # 4. Missing critical information (note: sensitive cases still route to human review)
    missing_items = [m.strip().lower() for m in (missing_information or []) if m.strip()]
    has_missing_critical = False
    if not (description or "").strip():
        has_missing_critical = True
        missing_items.append("description")
    if not (location or "").strip() and not (sensitive or identity_hiding):
        has_missing_critical = True
        missing_items.append("location")
    if any(k in item for item in missing_items for k in CRITICAL_MISSING_KEYS) and not (
        sensitive or identity_hiding
    ):
        has_missing_critical = True

    if has_missing_critical:
        blocking_flags.append("MISSING_CRITICAL_INFORMATION")
        reasons.append(
            "Critical information is missing ("
            + ", ".join(sorted(set(missing_items)))
            + "); clarification or human review required."
        )

    # 5. Citizen confirmation requirement
    if not citizen_confirmed:
        blocking_flags.append("CITIZEN_CONFIRMATION_REQUIRED")
        reasons.append("Citizen confirmation is required before official submission.")

    if blocking_flags:
        if blocking_flags == ["CITIZEN_CONFIRMATION_REQUIRED"]:
            decision = "AWAITING_CITIZEN_CONFIRMATION"
        else:
            decision = "HUMAN_REVIEW_REQUIRED"
        return PolicyEvaluationResult(
            policy_decision=decision,
            policy_reason=" ".join(reasons),
            human_review_required=True,
            sensitive=sensitive,
            identity_hiding=identity_hiding,
            auto_resolution_allowed=auto_resolution_allowed,
            blocking_flags=blocking_flags,
            confidence=confidence,
            confidence_level=confidence_level,
            ml_sensitive_flagged=ml_flagged,
            ml_sensitive_probability=ml_prob,
        )

    # Routine path: HIGH vs MEDIUM confidence handling
    if confidence_level == "MEDIUM":
        return PolicyEvaluationResult(
            policy_decision="OFFICER_REVIEW_RECOMMENDED",
            policy_reason=(
                f"Category {category.category_id} permits routine intake, but confidence is "
                f"MEDIUM ({confidence:.2f}); officer review is recommended."
            ),
            human_review_required=True,
            sensitive=sensitive,
            identity_hiding=identity_hiding,
            auto_resolution_allowed=auto_resolution_allowed,
            blocking_flags=["MEDIUM_CONFIDENCE_OFFICER_RECOMMENDED"],
            confidence=confidence,
            confidence_level=confidence_level,
            ml_sensitive_flagged=ml_flagged,
            ml_sensitive_probability=ml_prob,
        )

    return PolicyEvaluationResult(
        policy_decision="ROUTINE_ELIGIBLE",
        policy_reason=(
            f"Confirmed routine grievance under {category.category_id} ({category.subcategory}); "
            f"confidence is HIGH ({confidence:.2f}) and all safety checks passed."
        ),
        human_review_required=False,
        sensitive=sensitive,
        identity_hiding=identity_hiding,
        auto_resolution_allowed=auto_resolution_allowed,
        blocking_flags=[],
        confidence=confidence,
        confidence_level=confidence_level,
        ml_sensitive_flagged=ml_flagged,
        ml_sensitive_probability=ml_prob,
    )
