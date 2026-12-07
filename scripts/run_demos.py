"""Executable verification of Scenarios A, B, and C for HackFusion 4.0."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.config import get_settings
from backend.app.main import create_app
from backend.app.observability.langfuse_client import load_trace


def _assert_no_cot(trace: dict[str, Any] | None) -> None:
    if trace is None:
        raise AssertionError("Expected non-null trace record")
    serialized = json.dumps(trace).lower()
    for forbidden in ("chain_of_thought", "chain-of-thought", "<think>", "internal_monologue"):
        if forbidden in serialized:
            raise AssertionError(f"Forbidden chain-of-thought marker {forbidden!r} found in trace")


def run_all_demos(*, use_isolated_temp_db: bool = True) -> dict[str, Any]:
    """Run Scenarios A, B, and C end-to-end and return verified trace & result summary."""
    tmp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
    isolated_keys = (
        "DATABASE_URL",
        "LOCAL_DATA_DIR",
        "LLM_PROVIDER",
        "VOICE_STT_PROVIDER",
        "LANGFUSE_ENABLED",
        "QWEN_API_KEY",
        "GOOGLE_API_KEY",
        "SARVAM_API_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
    )
    prev_env = {k: os.environ.get(k) for k in isolated_keys}

    try:
        if use_isolated_temp_db:
            tmp_dir_obj = tempfile.TemporaryDirectory(prefix="hf_demo_", ignore_cleanup_errors=True)
            tmp_path = Path(tmp_dir_obj.name)
            os.environ["DATABASE_URL"] = f"sqlite:///{(tmp_path / 'demo.db').as_posix()}"
            os.environ["LOCAL_DATA_DIR"] = str(tmp_path)
        os.environ["LLM_PROVIDER"] = "mock"
        os.environ["VOICE_STT_PROVIDER"] = "mock"
        os.environ["LANGFUSE_ENABLED"] = "false"
        for key_name in (
            "QWEN_API_KEY",
            "GOOGLE_API_KEY",
            "SARVAM_API_KEY",
            "LANGFUSE_PUBLIC_KEY",
            "LANGFUSE_SECRET_KEY",
        ):
            os.environ[key_name] = ""
        get_settings.cache_clear()

        settings = get_settings()
        app = create_app()
        report: dict[str, Any] = {
            "llm_mode": settings.active_llm_mode,
            "langfuse_mode": "langfuse_cloud" if settings.langfuse_configured else "local_fallback",
            "scenarios": {},
        }

        with TestClient(app) as client:
            # --- Scenario A: Routine Pothole ---
            draft_a = client.post(
                "/api/intake/draft",
                json={
                    "complaint_text": (
                        "There is a pothole near Pathrad. "
                        "Two-wheelers are having difficulty passing."
                    )
                },
            ).json()
            assert draft_a["category_id"] == "C001"
            assert draft_a["department_id"] == "D001"
            assert draft_a["confidence_level"] == "HIGH"
            assert draft_a["confirmation_required"] is True

            sub_a = client.post(
                "/api/grievances",
                json={"thread_id": draft_a["thread_id"], "citizen_confirmed": True},
            ).json()
            assert sub_a["policy_decision"] == "ROUTINE_ELIGIBLE"
            assert sub_a["work_order_created"] is True
            assert sub_a["work_orders"][0]["is_simulated"] is True
            assert any(c["grievance_id"] == "GRV-00036" for c in sub_a["retrieved_cases"])
            trace_a = load_trace(sub_a["trace_id"], settings=settings)
            _assert_no_cot(trace_a)

            report["scenarios"]["A_routine"] = {
                "grievance_id": sub_a["grievance_id"],
                "category_id": sub_a["category_id"],
                "department_id": sub_a["department_id"],
                "confidence": sub_a["confidence"],
                "confidence_level": sub_a["confidence_level"],
                "policy_decision": sub_a["policy_decision"],
                "work_order_id": sub_a["work_orders"][0]["work_order_id"],
                "sla_days": sub_a["sla_days"],
                "sla_risk": sub_a["sla_risk"],
                "retrieved_evidence_ids": [c["grievance_id"] for c in sub_a["retrieved_cases"]],
                "audit_event_count": len(sub_a["audit_event_ids"]),
                "trace_id": sub_a["trace_id"],
                "trace_spans": [s["span_name"] for s in (trace_a or {}).get("spans", [])],
            }

            # --- Scenario B: Sensitive Women-Safety Concern ---
            draft_b = client.post(
                "/api/intake/draft",
                json={"complaint_text": "I want to confidentially report a women-safety concern."},
            ).json()
            assert draft_b["category_id"] == "C017"
            assert draft_b["sensitive"] is True
            assert draft_b["identity_hiding"] is True

            sub_b = client.post(
                "/api/grievances",
                json={"thread_id": draft_b["thread_id"], "citizen_confirmed": True},
            ).json()
            assert sub_b["policy_decision"] == "HUMAN_REVIEW_REQUIRED"
            assert sub_b["status"] == "HUMAN_REVIEW_REQUIRED"
            assert sub_b["human_review_required"] is True
            assert sub_b["work_order_created"] is False

            pub_b = client.get(
                f"/api/grievances/{sub_b['grievance_id']}",
                headers={"X-Demo-Role": "citizen"},
            ).json()
            assert pub_b["redacted_for_viewer"] is True
            assert "women-safety" not in pub_b["original_text"].lower()

            trace_b = load_trace(sub_b["trace_id"], settings=settings)
            _assert_no_cot(trace_b)

            report["scenarios"]["B_sensitive"] = {
                "grievance_id": sub_b["grievance_id"],
                "category_id": sub_b["category_id"],
                "sensitive": sub_b["sensitive"],
                "identity_hiding": sub_b["identity_hiding"],
                "policy_decision": sub_b["policy_decision"],
                "status": sub_b["status"],
                "work_order_created": sub_b["work_order_created"],
                "public_redacted": pub_b["redacted_for_viewer"],
                "audit_event_count": len(sub_b["audit_event_ids"]),
                "trace_id": sub_b["trace_id"],
                "trace_spans": [s["span_name"] for s in (trace_b or {}).get("spans", [])],
            }

            # --- Scenario C: Duplicate / SLA-Risk Case (Jamb drainage) ---
            sub_c1 = client.post(
                "/api/grievances",
                json={
                    "original_text": "The drainage problem near Jamb has happened again.",
                    "citizen_confirmed": True,
                },
            ).json()
            assert sub_c1["category_id"] == "C008"
            assert sub_c1["sla_days"] == 2
            assert sub_c1["sla_risk"] == "AT_RISK"
            assert sub_c1["duplicate_score"] >= 0.65
            trace_c1 = load_trace(sub_c1["trace_id"], settings=settings)
            _assert_no_cot(trace_c1)

            sub_c2 = client.post(
                "/api/grievances",
                json={
                    "original_text": "The drainage problem near Jamb has happened again.",
                    "citizen_confirmed": True,
                },
            ).json()
            assert sub_c2["grievance_id"] != sub_c1["grievance_id"]
            assert sub_c2["duplicate_score"] >= 0.85
            assert sub_c2["policy_decision"] == "DUPLICATE_ALERT_HUMAN_REVIEW"
            assert sub_c2["work_order_created"] is False
            trace_c2 = load_trace(sub_c2["trace_id"], settings=settings)
            _assert_no_cot(trace_c2)

            report["scenarios"]["C_duplicate_sla"] = {
                "first_grievance_id": sub_c1["grievance_id"],
                "first_duplicate_score": sub_c1["duplicate_score"],
                "first_sla_days": sub_c1["sla_days"],
                "first_sla_risk": sub_c1["sla_risk"],
                "first_trace_id": sub_c1["trace_id"],
                "repeat_grievance_id": sub_c2["grievance_id"],
                "repeat_duplicate_score": sub_c2["duplicate_score"],
                "repeat_policy_decision": sub_c2["policy_decision"],
                "repeat_work_order_created": sub_c2["work_order_created"],
                "both_ids_preserved": sub_c1["grievance_id"] != sub_c2["grievance_id"],
                "repeat_trace_id": sub_c2["trace_id"],
            }

        return report
    finally:
        for key, prev_val in prev_env.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val
        get_settings.cache_clear()
        if tmp_dir_obj is not None:
            try:
                from backend.app.db.session import get_engine

                get_engine(get_settings()).dispose()
            except (OSError, SQLAlchemyError, RuntimeError) as exc:
                logger.debug("Engine dispose skipped during cleanup: %s", exc)
            tmp_dir_obj.cleanup()


def main() -> int:
    report = run_all_demos(use_isolated_temp_db=True)
    out_dir = PROJECT_ROOT / "backend" / "local_data"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "demo_runs_report.json"
    out_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
