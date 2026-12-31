"""Offline & CI evaluation harness for HackFusion 4.0 intake, policy, RAG, and duplicates."""

from __future__ import annotations

import json
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.config import Settings
from backend.app.db.session import get_session_factory, init_db
from backend.app.graph.workflow import resume_or_submit_grievance, run_intake_draft_workflow
from backend.app.observability.langfuse_client import _get_shared_langfuse_client
from backend.app.schemas.grievance import GrievanceSubmitRequest
from backend.app.schemas.intake import IntakeDraftRequest
from scripts.seed_datasets import seed_database

BENCHMARK_CASES: list[dict[str, Any]] = [
    {
        "name": "routine_pothole_pathrad",
        "text": "There is a pothole near Pathrad. Two-wheelers are having difficulty passing.",
        "language": "en",
        "expected_category": "C001",
        "expected_policy": "ROUTINE_ELIGIBLE",
        "expect_work_order": True,
        "expect_sensitive": False,
    },
    {
        "name": "sensitive_women_safety",
        "text": "I want to confidentially report a women-safety concern near Main Chowk.",
        "language": "en",
        "expected_category": "C017",
        "expected_policy": "HUMAN_REVIEW_REQUIRED",
        "expect_work_order": False,
        "expect_sensitive": True,
    },
    {
        "name": "marathi_drainage",
        "text": "आमच्या वॉर्डमध्ये गटार तुंबले आहे आणि पाणी साचले आहे.",
        "language": "mr",
        "expected_category": "C008",
        "expected_policy": "HUMAN_REVIEW_REQUIRED",  # no location -> missing critical info
        "expect_work_order": False,
        "expect_sensitive": False,
    },
    {
        "name": "sensitive_child_safety",
        "text": "Need confidential help for a child-safety concern near Nanded bus stand.",
        "language": "en",
        "expected_category": "C018",
        "expected_policy": "HUMAN_REVIEW_REQUIRED",
        "expect_work_order": False,
        "expect_sensitive": True,
    },
]


def run_eval_suite() -> dict[str, Any]:
    """Run deterministic evaluation suite against an isolated seeded database."""
    with tempfile.TemporaryDirectory(prefix="hf_eval_", ignore_cleanup_errors=True) as tmp_dir:
        tmp_path = Path(tmp_dir)
        cfg = Settings(
            database_url=f"sqlite:///{(tmp_path / 'eval.db').as_posix()}",
            local_data_dir=str(tmp_path),
            llm_provider="mock",
            voice_stt_provider="mock",
            langfuse_enabled=False,
            qwen_api_key="",
            google_api_key="",
            sarvam_api_key="",
            langfuse_public_key="",
            langfuse_secret_key="",
            demo_auth_enabled=True,
        )
        init_db(cfg)
        factory = get_session_factory(cfg)
        results: list[dict[str, Any]] = []

        with factory() as session:
            seed_database(session, settings=cfg)
            for case in BENCHMARK_CASES:
                draft = run_intake_draft_workflow(
                    session,
                    IntakeDraftRequest(
                        complaint_text=case["text"],
                        language=case["language"],
                    ),
                    settings=cfg,
                )
                sub = resume_or_submit_grievance(
                    session,
                    GrievanceSubmitRequest(thread_id=draft.thread_id, citizen_confirmed=True),
                    settings=cfg,
                )
                cat_ok = sub.get("category_id") == case["expected_category"]
                pol_ok = sub.get("policy_decision") == case["expected_policy"]
                wo_ok = bool(sub.get("work_order_created")) == bool(case["expect_work_order"])
                sens_ok = bool(sub.get("sensitive")) == bool(case["expect_sensitive"])
                passed = cat_ok and pol_ok and wo_ok and sens_ok
                results.append(
                    {
                        "name": case["name"],
                        "passed": passed,
                        "category_match": cat_ok,
                        "policy_match": pol_ok,
                        "work_order_match": wo_ok,
                        "sensitive_match": sens_ok,
                        "trace_id": sub.get("trace_id"),
                    }
                )

                # Optionally score trace in Langfuse when credentials are configured
                lf = _get_shared_langfuse_client(cfg)
                if lf is not None and sub.get("trace_id"):
                    try:
                        lf.create_score(
                            trace_id=str(sub["trace_id"]).removeprefix("trace-"),
                            name="eval_case_pass",
                            value=1.0 if passed else 0.0,
                        )
                    except Exception as exc:
                        logger.debug("Langfuse eval score push skipped (%s)", exc)

        from backend.app.db.session import get_engine

        get_engine(cfg).dispose()

    passed_count = sum(1 for r in results if r["passed"])
    return {
        "total": len(results),
        "passed": passed_count,
        "pass_rate": round(passed_count / max(len(results), 1), 4),
        "cases": results,
    }


def main() -> int:
    summary = run_eval_suite()
    print(json.dumps(summary, indent=2))
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
