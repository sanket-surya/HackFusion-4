# API Documentation — HackFusion 4.0

Base URL (local development): `http://localhost:8000`
Interactive OpenAPI docs: `http://localhost:8000/docs`

Demo role headers used for verification (when `DEMO_AUTH_ENABLED=true`):
- `X-Demo-Role`: `citizen` (public redacted view), `officer_basic` (masked sensitive queue), `officer` / `admin` (authorised officer console)
- `X-Demo-Actor`: optional actor identifier recorded in `audit_logs`

## Health & Catalog

- `GET /` — API overview and live endpoint map.
- `GET /health` & `GET /api/health` — DB latency, seeded counts (`categories: 30`, `departments: 20`, `history_records: 800`, `active_grievances`), per-provider circuit breakers, cache, Langfuse mode, and SLA monitor status.
- `GET /api/categories` — Returns all 30 `category_master` policy rows (cached 5 min).
- `GET /api/departments` — Returns all 20 synthetic `department_directory` rows (cached 5 min).
- `GET /api/grievances/history?q=&category_id=&taluka=&limit=25` — Searches synthetic historical records (sensitive complaints redacted).

## Conversational Intake (Text & Voice), Tracking & Submission

- `POST /api/intake/draft` — Creates structured draft (`IntakeDraftResponse`) and pauses on LangGraph `interrupt()`.
- `POST /api/intake/voice` — Transcribes audio/transcript (`mock` or Gemini audio) and creates a structured draft (`VoiceIntakeResponse`).
- `GET /api/intake/status/{grievance_id}` — Citizen-facing status, work-order IDs, SLA countdown, and redacted audit timeline (`CitizenStatusOut`).
- `POST /api/grievances` — Resumes paused draft via `Command(resume=...)` (or creates + submits directly) through policy, RAG, duplicates, SLA, and routing/review actions.

## Grievances, Evidence, Duplicates, SLA & Audit

- `GET /api/grievances?category_id=&status=&taluka=&q=&limit=50` — Batch-loaded grievance list with role-based redaction.
- `GET /api/grievances/{grievance_id}` — Detailed grievance view including retrieved evidence, duplicate matches, work orders, and role-based redaction.
- `PATCH /api/grievances/{grievance_id}/assign` (officer-only) — Assigns valid `department_id` and records `OFFICER_ASSIGN_DEPARTMENT` audit event.
- `PATCH /api/grievances/{grievance_id}/status` — Allows citizen `disputed: true` escalation to `HUMAN_REVIEW_REQUIRED` or officer status updates (requires audit note for `RESOLVED`/`CLOSED`).
- `GET /api/grievances/{grievance_id}/duplicates` — Non-destructive duplicate links (`403` for non-officers on sensitive cases).
- `GET /api/grievances/{grievance_id}/sla` — SLA due date and risk recommendation (`is_recommendation=true`).
- `GET /api/grievances/{grievance_id}/audit` — Chronological audit events (redacted when protected).

## Officer Review Queue, Work Orders, Operations & Observability

- `GET /api/review-queue?status=PENDING|ALL` (officer-only, includes `sentiment` and `affected_scope`).
- `GET /api/review-queue/{item_id}` (officer-only).
- `POST /api/review-queue/{item_id}/action` (officer-only) — `APPROVE | OVERRIDE | REQUEST_INFO | ESCALATE`; `APPROVE` issues a simulated `WorkOrder` and SLA prediction.
- `GET /api/work-orders` — Lists simulated work orders (summaries masked for unprivileged viewers on protected cases).
- `POST /api/work-orders` (officer-only) — Issues a controlled simulated work order for a grievance.
- `GET /api/analytics/hotspots` — Taluka/locality hotspot analytics (cached 30s).
- `GET /api/operations/metrics` & `GET /api/analytics/metrics` — SQL-aggregated KPIs (`total_grievances`, `auto_routed_pct`, `sla_breach_rate_pct`, `top_categories`, `circuit_breaker`).
- `GET /api/incidents` & `GET /api/notifications` (officer-only) — Non-destructive incident clusters and simulated notification log.
- `GET /api/audit-logs?grievance_id=&limit=100` & `GET /api/audit-logs/{grievance_id}` — Global (`officer` only when unscoped) and per-grievance audit logs (sensitive entries redacted).
- `GET /api/traces?limit=25` and `GET /api/traces/{trace_or_grievance_id}` — Sanitized Langfuse / local fallback traces (supports lookup by `trace_id` or `grievance_id`, including paused drafts).
