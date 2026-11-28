# API Documentation — HackFusion 4.0

Base URL (local development): `http://localhost:8000`
Interactive OpenAPI docs: `http://localhost:8000/docs`

Demo role headers used for access & redaction verification:
- `X-Demo-Role`: `citizen` (public redacted view), `citizen_owner` (submitter confirmation), or `officer` (authorised officer console)
- `X-Demo-Actor`: optional actor identifier recorded in `audit_logs`

## Health & Catalog

- `GET /health` — Backend readiness, active LLM/Langfuse mode, and seeded row counts (`20`, `30`, `800`, `800`).
- `GET /api/categories` — Returns all 30 `category_master` policy rows.
- `GET /api/departments` — Returns all 20 synthetic `department_directory` rows.
- `GET /api/grievances/history?q=&category_id=&taluka=&limit=25` — Searches synthetic historical records (sensitive complaints redacted).

## Conversational Intake & Submission

- `POST /api/intake/draft`
  - Request: `{ "complaint_text": "...", "language": "en", "locality_hint": null }`
  - Response (`IntakeDraftResponse`): returns `thread_id`, `grievance_id`, structured draft, `confidence`, `confidence_level`, policy preview, `confirmation_required: true`, and `trace_id`.
- `POST /api/grievances`
  - Request: `{ "thread_id": "...", "citizen_confirmed": true, "description": "...", "category_id": "...", "location": "..." }`
  - Resumes checkpointed LangGraph workflow through `citizen_confirmation_node`, `policy_gate_node`, and downstream `human_review_node` or `retrieval_node -> duplicate_detection_node -> sla_prediction_node -> routing_node -> action_node`.

## Grievances, Evidence, Duplicates, SLA & Audit

- `GET /api/grievances?category_id=&status=&taluka=&q=&limit=50` — Lists live grievances with role-based redaction for sensitive complaints.
- `GET /api/grievances/{grievance_id}` — Detailed grievance view including retrieved evidence, duplicate matches, work orders, and role-based redaction.
- `PATCH /api/grievances/{grievance_id}/assign` (officer-only) — Assigns valid `department_id` and records `OFFICER_ASSIGN_DEPARTMENT` audit event.
- `PATCH /api/grievances/{grievance_id}/status` — Allows citizen `disputed: true` escalation to `HUMAN_REVIEW_REQUIRED` or officer status updates (requires audit note for `RESOLVED`/`CLOSED`).
- `GET /api/grievances/{grievance_id}/duplicates` — Returns non-destructive duplicate links.
- `GET /api/grievances/{grievance_id}/sla` — Returns SLA due date and risk recommendation (`is_recommendation=true`).
- `GET /api/grievances/{grievance_id}/audit` — Chronological audit events for a grievance.

## Officer Review Queue, Work Orders & Observability

- `GET /api/review-queue?status=PENDING|ALL` (officer-only, `403` for citizens).
- `GET /api/review-queue/{item_id}` (officer-only).
- `POST /api/review-queue/{item_id}/action` (officer-only) — Accepts `action` in `APPROVE | OVERRIDE | REQUEST_INFO | ESCALATE` with concise `decision_summary`.
- `GET /api/work-orders` — Lists simulated work orders (`is_simulated=true`).
- `GET /api/audit-logs?grievance_id=&limit=100` — Global audit log (`officer` only when unscoped).
- `GET /api/audit-logs/{grievance_id}` — Audit log for a single grievance.
- `GET /api/traces?limit=25` and `GET /api/traces/{trace_id}` — Sanitized Langfuse / local fallback trace spans.
