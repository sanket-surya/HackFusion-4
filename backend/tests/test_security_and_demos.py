"""Phase 6 security hardening and executable demo scenario verification tests."""

from __future__ import annotations

from pathlib import Path

from scripts.run_demos import run_all_demos


def test_frontend_never_references_secret_keys() -> None:
    frontend_src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    if not frontend_src.exists():
        return
    forbidden_tokens = [
        "SUPABASE_SERVICE_ROLE_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_API_KEY",
        "LANGFUSE_SECRET_KEY",
        "DATABASE_URL",
        "LLM_API_KEY",
    ]
    for path in frontend_src.rglob("*"):
        if path.is_file() and path.suffix in {".ts", ".tsx", ".js", ".jsx"}:
            content = path.read_text(encoding="utf-8")
            for tok in forbidden_tokens:
                assert tok not in content, f"Secret key name {tok} leaked in {path}"


def test_all_three_demo_scenarios_end_to_end() -> None:
    report = run_all_demos(use_isolated_temp_db=True)
    scenarios = report["scenarios"]
    assert scenarios["A_routine"]["policy_decision"] == "ROUTINE_ELIGIBLE"
    assert scenarios["B_sensitive"]["policy_decision"] == "HUMAN_REVIEW_REQUIRED"
    assert scenarios["B_sensitive"]["work_order_created"] is False
    assert scenarios["B_sensitive"]["public_redacted"] is True
    assert scenarios["C_duplicate_sla"]["both_ids_preserved"] is True
    assert scenarios["C_duplicate_sla"]["repeat_policy_decision"] == "DUPLICATE_ALERT_HUMAN_REVIEW"
