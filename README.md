# HackFusion 4.0 — Agentic AI for Grievance Redressal

> **SYNTHETIC PROTOTYPE NOTICE:** All dataset rows (`data_origin=SYNTHETIC_DEMO`), department emails (`@example.invalid`), mock webhooks (`MOCK-WEBHOOK-D00X`), simulated work orders (`is_simulated=true`), and AI classifications/predictions in this repository are synthetic demonstrations. No real citizen PII, government system, or external webhook/email is contacted.

An agentic civic grievance triage and officer decision-support prototype built with **LangGraph**, **FastAPI**, **SQLAlchemy 2.0**, **Langfuse v5 (with offline local trace fallback)**, and **LangChain**.

## Six Official Agentic AI Capabilities

1. **Conversational Intake**: Multilingual drafting (`en`, `mr`, `hi`) strictly constrained to database `category_master` IDs, returning a calibrated `confidence` (`HIGH` / `MEDIUM` / `LOW` / `INVALID`) and pausing for mandatory citizen confirmation before official submission.
2. **Safety and Policy Enforcement**: Deterministic Python policy engine (`backend/app/policy/rules.py`) reading `sensitive`, `identity_hiding`, `auto_resolution_allowed`, `sla_days`, and `responsible_department_id` directly from the database. Sensitive, identity-hiding, low/invalid-confidence, missing-critical-info, unconfirmed, or disputed cases always route to `HUMAN_REVIEW_REQUIRED`.
3. **Case Memory / RAG**: Hybrid vector + lexical retrieval (`backend/app/services/rag.py`) across 800 synthetic historical cases and live grievances. Every retrieved item carries `"Supporting evidence only. Not a final decision."` and redacts sensitive records.
4. **Duplicate Detection and Grouping**: Computes `0.60 * text_similarity + 0.25 * location_similarity + 0.15 * time_proximity` (`backend/app/services/duplicates.py`). Preserves every grievance reference ID independently and raises `POSSIBLE_RELATED` (>= 0.65) or `PROBABLE_DUPLICATE` (>= 0.85) alerts without silent merging or deletion.
5. **Predictive Intelligence**: Computes due dates and `ON_TRACK` / `AT_RISK` / `OVERDUE` status from `category_master.sla_days` (`backend/app/services/sla.py`), explicitly marked `is_recommendation=true`.
6. **Real-World Action / Tool Use**: Creates controlled simulated work orders (`is_simulated=true`) exclusively for policy-cleared routine cases, while blocking work orders on human-review routes and logging every tool authorization check.

## Repository Structure

```text
backend/app/
  api/routes/       # FastAPI routes (health, catalog, intake, grievances, review_queue,
                    #   work_orders, audit, traces, operations)
  db/               # SQLAlchemy 2.0 ORM models (12 tables, compound indexes) & session
  graph/            # LangGraph StateGraph nodes, conditional edges, pause/resume checkpoints
  observability/    # Langfuse SDK wrapper (cached client) + sanitized local JSON trace fallback
  policy/           # Deterministic confidence validation & DB-backed policy gate
  schemas/          # Pydantic v2 request/response contracts
  security/         # Shared RBAC helpers (require_officer, require_roles, ActorContext)
  services/         # audit (centralized), cache (HybridTTLCache), embeddings, intake LLM,
                    #   RAG, duplicates (SQL pre-filter), SLA, redaction
backend/tests/      # pytest suite (18 tests: datasets, confidence/policy, LangGraph,
                    #   RAG/duplicates/SLA, API, security/demos, upgrades)
db/migrations/      # Supabase PostgreSQL + pgvector DDL, HNSW/GIN indexes, and RLS policies
scripts/            # Idempotent CSV seeder (seed_datasets.py) + Scenarios A/B/C demo runner
```

## Quickstart (Local Prototype Mode — Zero External Credentials Required)

### 1. Setup & Seed

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r backend\requirements.txt
.\.venv\Scripts\python.exe scripts\seed_datasets.py --force
```

### 2. Start Backend API

```powershell
.\.venv\Scripts\uvicorn.exe backend.app.main:app --reload --port 8000
```

API root: `http://127.0.0.1:8000/` → returns service overview and endpoint map  
Swagger UI: `http://127.0.0.1:8000/docs`  
Health: `http://127.0.0.1:8000/api/health`

### 3. Run Verification & Demo Scenarios

```powershell
# Reseed (fresh DB)
.\.venv\Scripts\python.exe scripts\seed_datasets.py --force

# Lint
.\.venv\Scripts\python.exe -m ruff check --config backend\pyproject.toml backend scripts

# Tests (18 tests)
.\.venv\Scripts\python.exe -m pytest backend\tests -v

# End-to-end agentic demo scenarios A / B / C
.\.venv\Scripts\python.exe scripts\run_demos.py
```

> **Note:** `mypy` is not run in this environment (Windows Application Control policy blocks the compiled mypy extension). All type issues are caught by ruff's pyflakes checks and pytest.

## Key API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/` | Service overview + endpoint map |
| `GET` | `/api/health` | Health check with DB status |
| `GET` | `/docs` | Interactive Swagger UI |
| `POST` | `/api/intake/submit` | Submit a new grievance (LangGraph workflow) |
| `POST` | `/api/intake/confirm/{grievance_id}` | Citizen confirmation (resumes paused graph) |
| `GET` | `/api/grievances` | List/search grievances (role-aware redaction) |
| `GET` | `/api/grievances/{id}` | Single grievance detail + RAG evidence |
| `PATCH` | `/api/grievances/{id}/assign` | Officer department assignment |
| `PATCH` | `/api/grievances/{id}/status` | Status update / citizen dispute escalation |
| `GET` | `/api/grievances/{id}/duplicates` | Related-case links (never merged) |
| `GET` | `/api/grievances/{id}/sla` | SLA prediction (recommendation) |
| `GET` | `/api/grievances/{id}/audit` | Chronological audit trail |
| `GET` | `/api/review-queue` | Officer human-review queue |
| `POST` | `/api/review-queue/{id}/action` | Officer review decision |
| `GET` | `/api/work-orders` | Simulated work orders |
| `GET` | `/api/operations/hotspots` | Hotspot analytics (cached 30s) |
| `GET` | `/api/audit` | System-wide audit log |
| `GET` | `/api/traces/{grievance_id}` | Sanitized Langfuse/local trace |
| `GET` | `/api/categories` | Category master (cached 5 min) |
| `GET` | `/api/departments` | Department directory (cached 5 min) |
| `GET` | `/api/grievances/history` | 800-record synthetic history search |

## Architecture Highlights

- **RBAC**: `require_officer()` / `require_roles()` shared helpers in `backend/app/security/auth.py` — no inline role checks duplicated across routes.
- **Audit**: `append_audit_event()` in `backend/app/services/audit.py` — single centralized writer used by all graph nodes and API routes.
- **Cache**: `HybridTTLCache` in `backend/app/services/cache.py` — Redis when configured, thread-safe in-memory TTL fallback. Used for hotspot analytics (30s) and catalog endpoints (5 min). Invalidated on every DB mutation.
- **Idempotency**: LangGraph `resume_or_submit_grievance` guards against re-running completed workflows — prevents duplicate WorkOrders/SlaPredictions on retry.
- **N+1 elimination**: `operations.py` and `review_queue.py` use batch `.in_()` queries and grouped SQL aggregations instead of per-row DB round-trips.
- **DB indexes**: Compound indexes on `grievances(status, created_at)`, `grievances(category_id, status)`, `grievances(taluka, status)`, and `grievance_history(locality, status)` for fast filtered list queries.
- **Observability**: Langfuse client cached per credentials; local JSON trace fallback writes to `backend/local_data/traces/`. Traces sanitized for non-officer viewers (sensitive spans stripped).
- **Correlation**: `X-Request-ID` and `X-Process-Time-Ms` headers injected by `RequestCorrelationMiddleware` on every response.

## Environment Variables & Fallbacks

Copy `.env.example` to `.env` for optional cloud integrations:

- **Database**: Defaults to SQLite (`backend/local_data/grievance_demo.db`) when `DATABASE_URL` is omitted; supports Supabase PostgreSQL + `pgvector` using migrations in `db/migrations/`.
- **LLM Intake**: `LLM_PROVIDER=auto` selects Gemini (`GOOGLE_API_KEY`) or OpenAI (`OPENAI_API_KEY`) when configured, otherwise falls back transparently to `mock_local_structured`.
- **Observability**: Sends traces to Langfuse when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set, otherwise writes sanitized trace JSONs locally under `backend/local_data/traces/`.
- **Cache**: Set `REDIS_URL` (e.g. `redis://localhost:6379/0`) to enable Redis-backed cache; omit to use in-memory TTL fallback.
- **Auth**: Set `SUPABASE_JWT_SECRET` for production JWT validation. When `DEMO_AUTH_ENABLED=true` (default), use `X-Demo-Role: citizen | officer | officer_basic | admin` header for local testing.
