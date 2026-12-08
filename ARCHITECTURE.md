# Architecture — HackFusion 4.0 Grievance Redressal

## Responsibility Split

| Layer | Technology | Responsibility |
| --- | --- | --- |
| **API & Presenter Layer** | FastAPI (`backend/app/main.py`, `api/routes/`, `services/grievance_presenter.py`, `services/grievance_lifecycle.py`) | Thin HTTP routes (`intake.py`, `grievances.py`, `review_queue.py`), unified lifecycle state machine (`grievance_lifecycle.py` with premature-closure & invalid-status guards), `grievance_presenter.py` RBAC/redaction + `is_ai_recommendation`/`ai_disclaimer`, and per-IP sliding-window rate limiting on `/api/intake/draft` and `/api/intake/voice` (`HTTP 429` + `Retry-After`) |
| **Workflow Orchestration** | Modular LangGraph (`backend/app/graph/workflow.py`, `backend/app/graph/nodes/`) | Process-cached `StateGraph(GrievanceState)` (`_get_cached_graph`) with `SqlAlchemyCheckpointSaver`, `RunnableConfig`-resolved `db_session`/`settings`, `voice_transcribe_node`, clarification re-intake loop, early `route_after_policy` short-circuit, `route_after_retrieval` duplicate bypass for protected cases, atomic UoW `persist_and_finalize_node`, and split node modules (`intake.py`, `policy.py`, `enrichment.py`, `execution.py`) |
| **Deterministic Safety** | Python (`backend/app/policy/`) + Local ML Guardrail (`backend/app/ml/`) | Confidence thresholds (`HIGH`/`MEDIUM`/`LOW`/`INVALID`), DB `category_master` flag lookup, offline `ComplementNB` sensitive-case guardrail (`ml_sensitive_flagged`, active in Stage 1 drafts and Stage 2 policy gate), strict `HIGH` + `ROUTINE_ELIGIBLE` gating for simulated work orders (`MEDIUM` routes to `human_review_node`), and tool authorization |
| **Persistence & Access** | SQLAlchemy 2.0 + Alembic + PostgreSQL/SQLite (`backend/app/db/`, `backend/alembic/`, `db/migrations/`) | 13 relational/vector tables, Alembic DDL migrations, session-GUC RLS policies, HNSW + GIN `'simple'` RRF indexes, local SQLite default |
| **Resilience, Background SLA & AI** | `services/circuit_breaker.py`, `intake_llm.py`, `embeddings.py`, `rag.py`, `duplicates.py`, `sla_monitor.py` | Circuit breakers + `tenacity` single controlled retry (`max_retries=0` on client; `qwen` Groq `qwen/qwen3.8-27b` preserves complaint & routes to `HUMAN_REVIEW_REQUIRED` on failure; `sarvam_stt` → `gemini_audio` → local; `/api/health` scopes LLM breakers separately from STT), DB-URL-keyed `HybridTTLCache` for category catalog & known locations, offline 384-dim `blake2b` + multilingual synonym embeddings, PostgreSQL SQL Hybrid RRF (`'simple'` FTS + pre-limit CTE window), non-destructive duplicate clustering (`related_status`) + `detect_cluster_surge`, and APScheduler (`apscheduler>=3.10.4`) 15-minute `sla_monitor` risk escalation |
| **Observability & Evals** | Langfuse v5 OTel + `evals/run_evals.py` | Sanitized `TraceSession.record_span` generation metadata & latency spans (no graph-level `CallbackHandler` streaming of pre-policy text/audio), strict `allow_basic=False` trace redaction, prompt registry (`hackfusion-intake-v1`), zero raw CoT/PII exposure, sanitized local fallback, and offline-isolated evals/demos |
| **Container Runtime** | Docker (`Dockerfile`, `docker-compose.yml`) | Non-root `python:3.12-slim` image running `uvicorn backend.app.main:app` with `/api/health` check, orchestrated with `pgvector/pgvector:pg16` and `redis:7-alpine` via env-parameterized local defaults |

## Modular Backend Packages

- **`backend/app/graph/nodes/`**:
  - `intake.py`: `resolve_node_runtime`, `_holistic_priority`, `voice_transcribe_node`, `intake_node`, `structured_validation_node`, `_apply_citizen_resume_edits`, `citizen_confirmation_node` (re-runs `intake_node` extraction when `description` is clarified without an explicit `category_id`, and buffers `CITIZEN_CONFIRMATION` into `pending_audit_events`)
  - `policy.py`: `policy_gate_node`, `route_after_policy` (short-circuits `CITIZEN_CONFIRMATION_REQUIRED`, `MISSING_CRITICAL_INFORMATION`, or `CONFIDENCE_INVALID` straight to `human_review_node`), `human_review_node`
  - `enrichment.py`: `retrieval_node` (anonymized `subcategory + taluka` query on protected/ML-flagged cases), `route_after_retrieval` (skips `duplicate_detection_node` on protected cases), `duplicate_detection_node`, `sla_prediction_node`, `route_after_enrichment` (routes ONLY `ROUTINE_ELIGIBLE` + `HIGH` confidence + `not human_review_required` + `duplicate_score < 0.85` to `routing_node`)
  - `execution.py`: `routing_node`, `action_node`, `_persist_grievance_record`, `_persist_duplicates_and_alerts`, `persist_and_finalize_node` (atomic UoW commit barrier: flushes parent `Grievance` first, writes `WorkOrder`, `GrievanceDuplicate`, `SlaPrediction`, `ReviewQueueItem`, buffered `AuditLog`, `SimulatedNotification`, and `GrievanceEmbedding`, commits once, invalidates cache, then finishes trace), `serialize_state_for_checkpoint`
  - `__init__.py`: re-exports all 18 node, router, and runtime helper symbols via `__all__`
- **`backend/app/services/grievance_presenter.py` & `backend/app/services/grievance_lifecycle.py`**:
  - `grievance_presenter.py` exposes `build_policy_receipt`, `assemble_grievance_out`, `build_grievance_out`, `build_grievance_out_batch`, and `build_citizen_status_out` with `is_ai_recommendation` and `ai_disclaimer` propagation and zero cross-route imports.
  - `grievance_lifecycle.py` centralizes `ALLOWED_STATUS_VALUES`, `VALID_REVIEW_ACTIONS`, `find_pending_review_item`, and `act_on_review_item`, validating `new_status` in `/api/review-queue/{id}/action` and blocking premature `RESOLVED`/`CLOSED` transitions on sensitive/pending-review cases (`HTTP 409`).
- **Runtime Hardening (`backend/app/config.py`, `backend/app/main.py`)**:
  - Configurable sliding-window rate limiter (`intake_rate_limit_enabled: bool = True`, `intake_rate_limit_per_minute: int = 60`) protecting `/api/intake/draft` and `/api/intake/voice`.
  - `APScheduler` (`apscheduler>=3.10.4`) wired into FastAPI `lifespan` to run `_run_sla_monitor_tick` every 15 minutes and report status via `/api/health`.

## Unified LangGraph Workflow

```mermaid
flowchart TD
    START([Citizen Complaint / Voice]) --> voice_transcribe_node
    voice_transcribe_node --> intake_node
    intake_node --> structured_validation_node
    structured_validation_node --> citizen_confirmation["citizen_confirmation (native interrupt)"]
    citizen_confirmation -->|"clarified description (no category_id)"| intake_node
    citizen_confirmation -->|"Command(resume=...)"| policy_gate_node
    policy_gate_node -->|"unconfirmed / missing critical info / INVALID"| human_review_node
    policy_gate_node -->|"policy check passed"| retrieval_node
    retrieval_node -->|"sensitive / identity_hiding / ML flagged (anonymized RAG)"| sla_prediction_node
    retrieval_node -->|"non-sensitive"| duplicate_detection_node
    duplicate_detection_node --> sla_prediction_node
    sla_prediction_node -->|"MEDIUM / sensitive / disputed / dup >= 0.85"| human_review_node
    sla_prediction_node -->|"ROUTINE_ELIGIBLE & HIGH & dup < 0.85"| routing_node
    routing_node --> action_node
    human_review_node --> persist_and_finalize_node
    action_node --> persist_and_finalize_node
    persist_and_finalize_node --> END([Atomic DB Commit + Audited + Indexed + Traced])
```

## Database Schema (13 Tables)

1. `department_directory` — 20 synthetic departments (`is_real_contact=false`)
2. `category_master` — 30 categories (`sensitive`, `identity_hiding`, `auto_resolution_allowed`, `sla_days`, `responsible_department_id`)
3. `grievance_history` — 800 synthetic historical grievances joined cleanly to categories and departments
4. `grievances` — live citizen submissions with `policy_decision`, `confidence_level`, `sentiment`, `affected_scope`, `status`, `work_order_created`, `trace_id`
5. `grievance_embeddings` — 384-dim embeddings + hierarchical `search_text` + `redacted_summary` for PostgreSQL SQL RRF RAG and duplicate scoring
6. `grievance_duplicates` — non-destructive links preserving `new_grievance_id` and `related_grievance_id`
7. `sla_predictions` — due date and `ON_TRACK` / `AT_RISK` / `OVERDUE` (`is_recommendation=true`)
8. `review_queue` — officer human-review tasks with priority, sensitivity badges, and decision history
9. `work_orders` — controlled simulated work orders (`is_simulated=true`)
10. `audit_logs` — chronological decision audit trail (`output_summary` only, timestamp-indexed)
11. `graph_checkpoints` — persisted LangGraph pause/resume `SqlAlchemyCheckpointSaver` blobs keyed by `thread_id`
12. `attachments` — attachment metadata with `redacted` flag for protected records
13. `simulated_notifications` — mock department webhook/alert log (`is_simulated=true`, `dispatched_externally=false`)
