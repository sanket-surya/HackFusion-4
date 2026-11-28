# Architecture — HackFusion 4.0 Grievance Redressal

## Responsibility Split

| Layer | Technology | Responsibility |
| --- | --- | --- |
| **Workflow Orchestration** | LangGraph (`backend/app/graph/`) | Shared typed `GrievanceState`, node execution, pause/resume checkpointing in `graph_checkpoints`, conditional policy/duplicate edges |
| **Deterministic Safety** | Python (`backend/app/policy/`) | Confidence range parsing (`HIGH`/`MEDIUM`/`LOW`/`INVALID`), DB `category_master` flag lookup, blocking rules, tool authorization |
| **Persistence & Access** | SQLAlchemy 2.0 + Supabase SQL (`backend/app/db/`, `db/migrations/`) | 12 relational/vector tables, Supabase Auth/JWT-ready RLS policies, HNSW/GIN indexes, transparent SQLite fallback |
| **Observability** | Langfuse SDK + local trace store (`backend/app/observability/`) | Generation metadata, latency spans, confidence, policy route, retrieval IDs, tool authorization logs (zero chain-of-thought) |
| **User Interface** | Next.js + TypeScript + Tailwind (`frontend/src/`) | Citizen draft/confirmation flow, public redacted tracker, officer human-review console & trace inspector |

## LangGraph Workflow

```mermaid
flowchart TD
    START([Citizen Complaint]) --> intake_node
    intake_node --> structured_validation_node
    structured_validation_node --> pause([Pause for Citizen Confirmation])
    pause --> citizen_confirmation_node
    citizen_confirmation_node --> policy_gate_node
    policy_gate_node -->|sensitive / identity-hidden / low or invalid confidence / missing info / disputed / unconfirmed| human_review_node
    policy_gate_node -->|ROUTINE_ELIGIBLE or OFFICER_REVIEW_RECOMMENDED| retrieval_node
    retrieval_node --> duplicate_detection_node
    duplicate_detection_node -->|duplicate_score >= 0.85| human_review_node
    duplicate_detection_node -->|duplicate_score < 0.85| sla_prediction_node
    sla_prediction_node --> routing_node
    routing_node --> action_node
    human_review_node --> END([Persisted + Audited + Traced])
    action_node --> END
```

## Database Schema (12 Tables)

1. `department_directory` — 20 synthetic departments (`is_real_contact=false`)
2. `category_master` — 30 categories (`sensitive`, `identity_hiding`, `auto_resolution_allowed`, `sla_days`, `responsible_department_id`)
3. `grievance_history` — 800 synthetic historical grievances joined cleanly to categories and departments
4. `grievances` — live citizen submissions with `policy_decision`, `confidence_level`, `status`, `work_order_created`, `trace_id`
5. `grievance_embeddings` — 384-dim embeddings + `search_text` + `redacted_summary` for hybrid RAG and duplicate scoring
6. `grievance_duplicates` — non-destructive links preserving `new_grievance_id` and `related_grievance_id`
7. `sla_predictions` — due date and `ON_TRACK` / `AT_RISK` / `OVERDUE` (`is_recommendation=true`)
8. `review_queue` — officer human-review tasks with priority, sensitivity badges, and decision history
9. `work_orders` — controlled simulated work orders (`is_simulated=true`)
10. `audit_logs` — chronological decision audit trail (`output_summary` only)
11. `graph_checkpoints` — persisted pause/resume state snapshots keyed by `thread_id`
12. `attachments` — attachment metadata with `redacted` flag for protected records
