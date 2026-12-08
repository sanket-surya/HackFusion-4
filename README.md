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
  db/               # SQLAlchemy 2.0 ORM models (13 tables), SQLite/PostgreSQL engine & LangGraph checkpointer
  evals/            # Offline/CI evaluation suite with optional Langfuse score logging
  graph/            # Unified LangGraph StateGraph + modular nodes/ package & workflow.py
  ml/               # Dedicated trained sensitive-case ML classifier (ComplementNB) + artifacts/
  observability/    # Langfuse v5 OTel wrapper + sanitized local JSON trace fallback
  policy/           # Deterministic confidence validation & DB-backed policy gate + ML guardrail
  schemas/          # Pydantic v2 request/response contracts
  security/         # Shared JWT/JWKS + demo RBAC helpers (can_view_sensitive, require_officer)
  services/         # audit, cache (HybridTTLCache), circuit_breaker, embeddings,
                    #   grievance_lifecycle, grievance_presenter, intake_llm,
                    #   RAG (PostgreSQL SQL RRF), duplicates + cluster surge,
                    #   SLA, sla_monitor, redaction, work_orders
backend/alembic/    # Alembic DDL migrations targeting PostgreSQL or SQLite
backend/tests/      # pytest suite (47 tests across 12 modules)
db/migrations/      # PostgreSQL + pgvector DDL, HNSW/GIN indexes, and session-GUC RLS policies
scripts/            # CSV seeder (seed_datasets.py), ML trainer (train_sensitive_classifier.py), demos (run_demos.py)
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

Portal UI (`Accept: text/html`): `http://127.0.0.1:8000/` (or `http://127.0.0.1:8000/portal`)  
API root (JSON clients): `http://127.0.0.1:8000/` (`portal_url: "/portal"`)  
Swagger UI: `http://127.0.0.1:8000/docs`  
Health: `http://127.0.0.1:8000/api/health`

### 3. Run Verification & Demo Scenarios

```powershell
# Reseed (fresh DB)
.\.venv\Scripts\python.exe scripts\seed_datasets.py --force

# Lint
.\.venv\Scripts\python.exe -m ruff check --config backend\pyproject.toml backend scripts

# Tests (47 tests across 12 suites)
.\.venv\Scripts\python.exe -m pytest backend\tests -v

# Retrain / evaluate dedicated ML sensitive-case classifier
.\.venv\Scripts\python.exe scripts\train_sensitive_classifier.py

# Evaluation harness (4 benchmark cases)
.\.venv\Scripts\python.exe -m backend.app.evals.run_evals

# End-to-end agentic demo scenarios A / B / C
.\.venv\Scripts\python.exe scripts\run_demos.py

# Alembic migrations (SQLite default or configured DATABASE_URL)
.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head
```

> **Note:** `mypy` is not run in this environment (Windows Application Control policy blocks the compiled mypy extension). All type issues are caught by ruff's pyflakes checks and pytest.

## Key API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/` | Sutra Portal UI for browsers (`Accept: text/html`) or service overview JSON for API clients |
| `GET` | `/portal` | Sutra Municipal Services Portal UI (`Index.html`) |
| `GET` | `/api/health` | Health check with DB status |
| `GET` | `/docs` | Interactive Swagger UI |
| `POST` | `/api/intake/draft` | Draft extraction (pauses on LangGraph `interrupt()`) |
| `POST` | `/api/intake/voice` | Voice transcription + draft inside LangGraph (`voice_transcribe_node`) |
| `GET` | `/api/intake/status/{grievance_id}` | Citizen status, SLA countdown, and redacted timeline |
| `POST` | `/api/grievances` | Confirm & resume LangGraph workflow (`Command(resume=...)`) |
| `GET` | `/api/grievances` | List/search grievances (batched, role-aware redaction) |
| `GET` | `/api/grievances/{id}` | Single grievance detail + RAG evidence |
| `PATCH` | `/api/grievances/{id}/assign` | Officer department assignment |
| `PATCH` | `/api/grievances/{id}/status` | Status update / citizen dispute escalation |
| `GET` | `/api/grievances/{id}/duplicates` | Related-case links (officer-only for sensitive cases) |
| `GET` | `/api/grievances/{id}/sla` | SLA prediction (recommendation) |
| `GET` | `/api/grievances/{id}/audit` | Chronological audit trail (redacted when protected) |
| `GET` | `/api/review-queue` | Officer human-review queue (includes `sentiment`) |
| `POST` | `/api/review-queue/{id}/action` | Officer decision (`APPROVE` issues simulated work order) |
| `GET` / `POST` | `/api/work-orders` | List (redacted if protected) / issue simulated work orders |
| `GET` | `/api/analytics/hotspots` | Hotspot analytics (cached 30s) |
| `GET` | `/api/operations/metrics` | SQL-aggregated operational KPIs & circuit-breaker state |
| `GET` | `/api/incidents` | Duplicate incident clusters (non-destructive) |
| `GET` | `/api/notifications` | Simulated notifications (masked for `officer_basic`) |
| `GET` | `/api/audit-logs` | System-wide audit log (officer-only unscoped) |
| `GET` | `/api/traces/{trace_or_grievance_id}` | Sanitized Langfuse/local trace by `trace_id` or `grievance_id` |
| `GET` | `/api/categories` | Category master (cached 5 min) |
| `GET` | `/api/departments` | Department directory (cached 5 min) |
| `GET` | `/api/grievances/history` | 800-record synthetic history search |

## Environment Variables & Fallbacks

Copy `.env.example` to `.env` for optional cloud integrations:

- **Database (SQLite default / Optional PostgreSQL + pgvector)**: Defaults to local SQLite (`backend/local_data/grievance_demo.db`) when `DATABASE_URL` is omitted; supports standard PostgreSQL + `pgvector` by setting `DATABASE_URL` and running `.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head`.
- **LLM & Voice Intake**: `LLM_PROVIDER=auto` selects Groq-hosted Qwen 3.8 27B (`QWEN_API_KEY` + `QWEN_BASE_URL=https://api.groq.com/openai/v1`, `QWEN_MODEL=qwen/qwen3.8-27b`) with at most 1 controlled retry; on failure it preserves the original complaint and routes to clarification / `HUMAN_REVIEW_REQUIRED` (and falls back to `mock_local_structured` when no keys are set). Voice STT uses Sarvam (`SARVAM_API_KEY`, `saaras:v4`) -> Gemini Audio (`GOOGLE_API_KEY`) -> `mock_voice_transcriber`.
- **Local Embeddings & Sensitive Guardrail**: Uses deterministic offline 384-dim `blake2b` + multilingual synonym embeddings (zero network calls/mismatch) and the local `ComplementNB` sensitive-case classifier (`backend/app/ml/artifacts/sensitive_classifier.joblib`).
- **Observability**: Sends sanitized node spans to Langfuse when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set (raw complaint text, audio payloads, and PII are scrubbed before export and never streamed via graph callbacks), otherwise writes sanitized trace JSONs locally under `backend/local_data/traces/`.
- **Cache**: Set `REDIS_URL` (e.g. `redis://localhost:6379/0`) to enable Redis-backed cache; omit to use in-memory TTL fallback.
- **Auth**: Set `JWT_SECRET` or `JWT_JWKS_URL` for production JWT validation. When `DEMO_AUTH_ENABLED=true` (default), use `X-Demo-Role: citizen | officer | officer_basic | admin` header for local testing.
