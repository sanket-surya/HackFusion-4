# Architecture — HackFusion 4.0 Grievance Redressal

## Responsibility Split

| Layer | Technology | Responsibility |
| --- | --- | --- |
| **API & Presenter Layer** | FastAPI (`backend/app/main.py`, `api/routes/`, `services/grievance_presenter.py`) | Thin HTTP routes (`intake.py` and `grievances.py` decoupled via `grievance_presenter.py`), RBAC/public sensitive redaction, N+1 batch loading, and per-IP sliding-window rate limiting on `/api/intake/draft` and `/api/intake/voice` (`HTTP 429` + `Retry-After`) |
| **Workflow Orchestration** | Modular LangGraph (`backend/app/graph/workflow.py`, `backend/app/graph/nodes/`) | Single `StateGraph(GrievanceState)` with `SqlAlchemyCheckpointSaver`, `RunnableConfig`-resolved `db_session`/`settings`, native `interrupt()` / `Command(resume=...)` HITL, and split node modules (`intake.py`, `policy.py`, `enrichment.py`, `execution.py`) |
| **Deterministic Safety & ML Guardrail** | Python + scikit-learn (`backend/app/policy/`, `backend/app/ml/`) | Confidence thresholds (`HIGH`/`MEDIUM`/`LOW`/`INVALID`), DB `category_master` flag lookup, dedicated `ComplementNB` sensitive-case classifier (`PR-AUC 0.8949`, `Recall 0.8319`), blocking rules, and tool authorization |
| **Persistence & Access** | SQLAlchemy 2.0 + Alembic + PostgreSQL/SQLite (`backend/app/db/`, `backend/alembic/`, `db/migrations/`) | 13 relational/vector tables, Alembic DDL migrations, session-GUC RLS policies, HNSW + GIN RRF indexes, local SQLite default |
| **Resilience, Background SLA & AI** | `services/circuit_breaker.py`, `intake_llm.py`, `rag.py`, `duplicates.py`, `sla_monitor.py` | Per-provider circuit breakers + `tenacity` retries + timeouts (`gemini` ↔ `openai` → local), PostgreSQL SQL Hybrid RRF, non-destructive duplicate clustering + `detect_cluster_surge`, and APScheduler (`apscheduler>=3.10.4`) 15-minute `sla_monitor` risk escalation |
| **Observability & Evals** | Langfuse v5 OTel + `evals/run_evals.py` | Generation metadata, latency spans, prompt registry (`hackfusion-intake-v1`), zero raw CoT/PII exposure, sanitized local fallback |
| **Container Runtime** | Docker (`Dockerfile`, `docker-compose.yml`) | Non-root `python:3.12-slim` image running `uvicorn backend.app.main:app` with `/api/health` check, orchestrated with `pgvector/pgvector:pg16` and `redis:7-alpine` via env-parameterized local defaults |

## Modular Backend Packages

- **`backend/app/graph/nodes/`**:
  - `intake.py`: `resolve_node_runtime`, `_holistic_priority`, `intake_node`, `structured_validation_node`, `_apply_citizen_resume_edits`, `citizen_confirmation_node`
  - `policy.py`: `policy_gate_node`, `human_review_node`
  - `enrichment.py`: `retrieval_node`, `duplicate_detection_node`, `sla_prediction_node`, `route_after_enrichment`
  - `execution.py`: `routing_node`, `action_node`, `_persist_grievance_record`, `_persist_duplicates_and_alerts`, `persist_and_finalize_node`, `serialize_state_for_checkpoint`
  - `__init__.py`: re-exports all 12 workflow node/router symbols plus helper utilities for backwards compatibility
- **`backend/app/services/grievance_presenter.py`**:
  - Exposes `build_policy_receipt`, `assemble_grievance_out`, `build_grievance_out`, `build_grievance_out_batch`, and `build_citizen_status_out`, keeping `api/routes/intake.py` and `api/routes/grievances.py` thin with zero cross-route imports.
- **Runtime Hardening (`backend/app/config.py`, `backend/app/main.py`)**:
  - Configurable sliding-window rate limiter (`intake_rate_limit_enabled: bool = True`, `intake_rate_limit_per_minute: int = 60`) protecting `/api/intake/draft` and `/api/intake/voice`.
  - `APScheduler` (`apscheduler>=3.10.4`) wired into FastAPI `lifespan` to run `_run_sla_monitor_tick` every 15 minutes and report status via `/api/health`.

## Unified LangGraph Workflow

```mermaid
flowchart TD
    START([Citizen Complaint]) --> intake_node
    intake_node --> structured_validation_node
    structured_validation_node --> citizen_confirmation["citizen_confirmation (native interrupt)"]
    citizen_confirmation -->|"Command(resume=...)"| policy_gate_node
    policy_gate_node --> retrieval_node
    retrieval_node --> duplicate_detection_node
    duplicate_detection_node --> sla_prediction_node
    sla_prediction_node -->|"sensitive / low conf / disputed / dup >= 0.85"| human_review_node
    sla_prediction_node -->|"ROUTINE_ELIGIBLE or OFFICER_REVIEW_RECOMMENDED & dup < 0.85"| routing_node
    routing_node --> action_node
    human_review_node --> persist_and_finalize_node
    action_node --> persist_and_finalize_node
    persist_and_finalize_node --> END([Persisted + Audited + Indexed + Traced])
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
