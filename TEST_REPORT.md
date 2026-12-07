# Test & Verification Report — HackFusion 4.0 (Backend-Only)

All checks below target the backend-only **FastAPI + Unified LangGraph + Langfuse v5 + SQLite (default) / optional PostgreSQL (`pgvector`)** repository.

## Summary Table

| Check | Command | Result | Scope |
| --- | --- | --- | --- |
| Dataset validation & seeding | `.\.venv\Scripts\python.exe scripts\seed_datasets.py --force` | Passed | 20 departments, 30 categories, 800 history rows, 800 embeddings; all 3 joins valid |
| ML sensitive classifier | `.\.venv\Scripts\python.exe scripts\train_sensitive_classifier.py` | **Passed** | `ComplementNB` (`StratifiedGroupKFold` PR-AUC `0.8949`, ROC-AUC `0.9251`, Recall `0.8319`, threshold `0.45`) saved to `backend/app/ml/artifacts/` |
| Backend unit & integration tests | `.\.venv\Scripts\python.exe -m pytest backend\tests -v` | **47 passed** | Datasets, policy/ML `ComplementNB` guardrail, LangGraph modular nodes & voice/clarification/atomic UoW, Sarvam STT & Qwen->Gemini failover, offline 384-dim embeddings, RAG/duplicates/SLA/surge, API/redaction/trace privacy & lifecycle guards, rate limit, Langfuse v5 OTEL & JWT |
| Python linter | `.\.venv\Scripts\python.exe -m ruff check --config backend\pyproject.toml backend scripts` | **All checks passed** | All Python modules in `backend/` and `scripts/` |
| Evaluation harness | `.\.venv\Scripts\python.exe -m backend.app.evals.run_evals` | **4/4 passed** | Deterministic intake, policy gate, work-order authorization, and sensitivity checks across benchmark cases |
| Demo Scenarios E2E | `.\.venv\Scripts\python.exe scripts\run_demos.py` | **Passed (exit 0)** | Scenario A (`ROUTINE_ELIGIBLE`), Scenario B (`HUMAN_REVIEW_REQUIRED` + public redaction), Scenario C (`POSSIBLE_RELATED` -> `PROBABLE_DUPLICATE` without silent merge) |
| Alembic migrations | `.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini history` | Passed | Baseline schema revision for SQLite / optional PostgreSQL |

> **Note on `mypy`:** `mypy` is omitted from the local verification list because Windows Application Control blocks its compiled extension in this environment; static issues and style rules are enforced via `ruff` and `pytest`.

## Covered Test Suites (`backend/tests/`)

- `test_datasets.py` (3 tests): CSV schemas, unique IDs, all 3 joins, zero auto-closed sensitive records, `is_real_contact=False`, and `/health` + `/api/categories` + `/api/departments` + `/api/grievances/history`.
- `test_confidence_policy.py` (3 tests): `HIGH`/`MEDIUM`/`LOW`/`INVALID` thresholds (including `bool`, `NaN`, `Inf`, negative, `>1.0`), DB flag policy reads for `C010`/`C017`/`C018`/`C026`/`C030`, and deterministic blocking for unconfirmed/disputed/missing info.
- `test_graph_phase2.py` (2 tests): Pause/resume draft confirmation flow, simulated work order creation for routine Pathrad pothole, work order blocking on sensitive women-safety concern, and trace span recording.
- `test_rag_duplicates_sla.py` (3 tests): SLA `ON_TRACK`/`AT_RISK`/`OVERDUE` thresholds, duplicate thresholds (`0.85`/`0.65`), Pathrad `GRV-00036` evidence notice, and Jamb drainage non-destructive duplicate detection preserving both IDs.
- `test_api_full.py` (1 test): Public redaction on `GET /api/grievances` and `GET /api/grievances/{id}`, officer-only `403` guards on `/api/review-queue` and `/api/audit-logs`, officer escalation action, simulated work order verification, citizen dispute escalation, and zero chain-of-thought checks.
- `test_security_and_demos.py` (2 tests): Ensures no secret leaks in client code (no-op when backend-only) and runs all 3 demo scenarios end-to-end via `scripts/run_demos.py`.
- `test_improvements.py` (3 tests): Dual-model failover + per-provider circuit breakers, PostgreSQL URL config & `SqlAlchemyCheckpointSaver` resume across instances, voice intake, metrics, redaction, and officer work orders.
- `test_upgrades.py` (4 tests): Langfuse v5 OTel trace ID & sanitization, JWT enforcement when `DEMO_AUTH_ENABLED=false`, sentiment/policy receipt/incidents/notifications/hotspots, and workflow idempotency/priority sync/middleware.
- `test_architecture_hardening.py` (4 tests): `detect_cluster_surge()` 30-day recurring surge alert, `_run_sla_monitor_tick()` overdue escalation + `AuditLog` write, HTTP `429` + `Retry-After` intake rate limiting, and AST/module guards for decoupled routes & `graph/nodes/`.
- `test_sensitive_classifier.py` (13 tests): Artifact CV benchmark checks, routine EN/MR false-positive checks, paraphrased/MR sensitive detection, `evaluate_policy_gate` override of misclassified routine `C001`, and E2E draft/submit redaction + `/api/health` classifier readiness.
- `test_workflow_improvements.py` (5 tests): `MEDIUM` confidence (`0.75`) routing to `HUMAN_REVIEW_REQUIRED` without work-order creation, clarification re-intake loop re-classification, voice-in-LangGraph `voice_transcription` trace span, atomic UoW commit + `is_ai_recommendation`/`ai_disclaimer` propagation, and lifecycle guards on invalid `new_status` (`400`) & premature sensitive close (`409`).
- `test_providers_sarvam_qwen_gemini.py` (4 tests): Qwen primary `base_url`/`max_retries=0` & hallucinated `category_id` failover to Gemini, Sarvam STT multipart header/model/language payload & failover, offline 384-dim `blake2b` embeddings & `ComplementNB` sensitive classifier with zero HTTP calls, and Stage 1 ML draft checkpoint flagging, `officer_basic` trace redaction, and scoped `/api/health` breakers.
