# Architecture — HackFusion 4.0 Grievance Redressal

## Responsibility Split

| Layer | Technology | Responsibility |
| --- | --- | --- |
| **Workflow Orchestration** | Unified LangGraph (`backend/app/graph/`) | Single `StateGraph(GrievanceState)` with `SqlAlchemyCheckpointSaver`, native `interrupt()` / `Command(resume=...)` HITL, conditional enrichment routing, and shared `persist_and_finalize_node` |
| **Deterministic Safety** | Python (`backend/app/policy/`) | Confidence thresholds (`HIGH`/`MEDIUM`/`LOW`/`INVALID`), DB `category_master` flag lookup, blocking rules, and tool authorization |
| **Persistence & Access** | SQLAlchemy 2.0 + Alembic + PostgreSQL/SQLite (`backend/app/db/`, `backend/alembic/`, `db/migrations/`) | 13 relational/vector tables, Alembic DDL migrations, session-GUC RLS policies, HNSW + GIN RRF indexes, local SQLite default |
| **Resilience & AI** | `services/circuit_breaker.py`, `intake_llm.py`, `rag.py`, `duplicates.py` | Per-provider circuit breakers + `tenacity` retries + timeouts (`gemini` ↔ `openai` → local), PostgreSQL SQL Hybrid RRF, non-destructive duplicate clustering + `CLUSTER_SURGE` |
| **Observability & Evals** | Langfuse v5 OTel + `evals/run_evals.py` | Generation metadata, latency spans, prompt registry (`hackfusion-intake-v1`), zero raw CoT/PII exposure, sanitized local fallback |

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
