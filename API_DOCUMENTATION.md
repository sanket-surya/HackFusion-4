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

- `POST /api/intake/draft` — Creates structured draft (`IntakeDraftResponse`, Groq Qwen 3.8 27B primary / Gemini fallback / offline local structured) and pauses on LangGraph `interrupt()`.
- `POST /api/intake/voice` — Transcribes audio (`Sarvam saaras:v4` -> `Gemini audio` -> local mock) inside LangGraph and creates a structured draft (`VoiceIntakeResponse`).
- `GET /api/intake/status/{grievance_id}` — Citizen-facing status, work-order IDs, SLA countdown, and redacted audit timeline (`CitizenStatusOut`; masks category/department/timeline metadata on protected records for unauthorized viewers).
- `POST /api/grievances` — Resumes paused draft via `Command(resume=...)` (with citizen thread ownership verification) or creates + submits directly through policy, RAG, duplicates, SLA, and routing/review actions.

## Grievances, Evidence, Duplicates, SLA & Audit

- `GET /api/grievances?category_id=&status=&taluka=&q=&limit=50` — Batch-loaded grievance list with role-based redaction.
- `GET /api/grievances/{grievance_id}` — Detailed grievance view including retrieved evidence, duplicate matches, work orders, and role-based redaction.
- `PATCH /api/grievances/{grievance_id}/assign` (officer-only) — Assigns valid `department_id` and records `OFFICER_ASSIGN_DEPARTMENT` audit event.
- `PATCH /api/grievances/{grievance_id}/status` — Allows citizen `disputed: true` escalation to `HUMAN_REVIEW_REQUIRED` or officer status updates (requires audit note for `RESOLVED`/`CLOSED`).
- `GET /api/grievances/{grievance_id}/duplicates` — Non-destructive duplicate links (`403` for non-officers on sensitive cases).
- `GET /api/grievances/{grievance_id}/sla` — SLA due date and risk recommendation (`is_recommendation=true`).
- `GET /api/grievances/{grievance_id}/audit` — Chronological audit events (redacted when protected).
- `GET /api/grievances/{grievance_id}/attachments` — Lists validated evidence attachments (`redacted_for_viewer` masks filenames/URLs on protected grievances).
- `POST /api/grievances/{grievance_id}/attachments` (`201`) — Uploads multipart evidence (`PNG`, `JPG`, `WEBP`, `GIF`, `PDF`, `TXT`, max 5 MiB) with magic-byte verification (owner or officer).
- `GET /api/grievances/{grievance_id}/attachments/{attachment_id}` — Downloads attachment bytes cleanly (`Content-Disposition: attachment`, owner or officer on protected records).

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

## HackFusion 4.0 Extensions (Policy Updates, Prompt Guard, Tasks/Loops, Evidence, Connectivity, Root Causes, Escalation)

- `GET /api/policies/current` & `GET /api/policies/history` — Active policy snapshot (`V1`/`V2`/`V3`/`V4`), dynamic `fields.csv` definitions, `local_rules` count, and activation/rejection history log.
- `POST /api/policies/activate` (officer-only) — Atomic live activation of versioned CSV snapshots (`V2`–`V4` or custom bundle) with strict pre-write validation (`422` row/cause rollback on error), zero-restart rule replacement, and open-case re-evaluation without duplicating work orders.
- `POST /api/policies/grievances/{grievance_id}/answers` — Submit missing or updated dynamic `answers_json` fields without restarting the grievance.
- `GET /api/grievances/{grievance_id}/tasks` & `POST /api/grievances/{grievance_id}/tasks` (create is officer-only) — Linked multi-department tasks with DAG `depends_on_task_ids` (`BLOCKED`/`READY`/`IN_PROGRESS`/`COMPLETED`/`LOOP_HALTED`).
- `PATCH /api/tasks/{task_id}/status` & `POST /api/tasks/{task_id}/transfer` (officer-only) — Advances dependencies automatically; halts unchanged circular `A -> B -> A` transfers and assigns senior coordination cell (`D020`).
- `POST /api/grievances/{grievance_id}/verify-repair` (officer-only) & `GET /api/grievances/{grievance_id}/verifications` — Compares before/after repair images, SHA-256 reuse, perceptual/crop similarity, and EXIF GPS/timestamps; routes doubtful or plausible repairs to human review (`AI alone cannot prove repair`).
- `POST /api/grievances/check-silent` (officer-only) — Sends reminders for unanswered drafts/clarifications and escalates silent urgent cases to human attention (silence never auto-closes).
- `GET /api/analytics/root-causes` — Separates single-event concurrent bursts (`SINGLE_INCIDENT_CLUSTER`) from recurring multi-month infrastructure defects (`RECURRING_ROOT_CAUSE_SUSPECTED`) with uncertainty notes and preventive inspection proposals.
- `POST /api/grievances/{grievance_id}/escalate-check` (officer-only) — Simulated/real clock SLA & escalation ladder evaluator (`Duty Officer -> Supervisor -> Senior Officer -> HUMAN_INTERVENTION_REQUIRED`) processing each trigger once while preserving original `submission_date` and evidence.
