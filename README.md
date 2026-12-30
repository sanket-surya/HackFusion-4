# HackFusion 4.0 — Agentic AI for Grievance Redressal

> **SYNTHETIC PROTOTYPE NOTICE:** All dataset rows (`data_origin=SYNTHETIC_DEMO`), department emails (`@example.invalid`), mock webhooks (`MOCK-WEBHOOK-D00X`), simulated work orders (`is_simulated=true`), and AI classifications/predictions in this repository are synthetic demonstrations. No real citizen PII, government system, or external webhook/email is contacted.

> **EVENT WEBSITE vs. APP DEPLOYMENT:** The official competition website is [`https://hackfusion.in/`](https://hackfusion.in/), which publishes the HackFusion 4.0 Agentic AI problem statement, datasets, and challenge rules. There is **no hosted web deployment** at that domain or on GitHub Pages for this repository — the working **Sutra AI** React frontend (`frontend/dist`), legacy **Sutra Municipal Services Portal** (`/portal`), and FastAPI backend in this codebase run locally (or via the included [`Dockerfile`](Dockerfile) / [`docker-compose.yml`](docker-compose.yml)) at `http://127.0.0.1:8000/` (`Accept: text/html`) and `http://127.0.0.1:8000/portal`.

An agentic civic grievance triage and officer decision-support prototype built with **LangGraph**, **FastAPI**, **SQLAlchemy 2.0**, **React 19 + Vite**, **Neon Lakebase Postgres (`pgvector` + RLS) with automatic SQLite offline fallback**, **Langfuse v5 (with offline local trace fallback)**, and **LangChain**.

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
  api/routes/       # FastAPI routes (health, catalog, policies, intake, coordination,
                    #   grievances, review_queue, work_orders, audit, traces, operations, chat, translation)
  db/               # SQLAlchemy 2.0 ORM models (20 tables), SQLite/Neon PostgreSQL hybrid engine & checkpointer
  evals/            # Offline/CI evaluation suite with optional Langfuse score logging
  graph/            # Unified LangGraph StateGraph + modular nodes/ package & workflow.py
  ml/               # Dedicated trained sensitive-case ML classifier (ComplementNB) + artifacts/
  observability/    # Langfuse v5 OTel wrapper + sanitized local JSON trace fallback
  policy/           # Deterministic confidence validation & DB-backed policy gate + ML guardrail
  schemas/          # Pydantic v2 request/response contracts
  security/         # Shared JWT/JWKS, demo RBAC helpers & prompt-injection guard
  services/         # attachments, audit, cache, chatbot, circuit_breaker, connectivity, duplicates,
                    #   embeddings, escalation, grievance_lifecycle, grievance_presenter,
                    #   intake_llm, intake_nlp, policy_updates, rag, redaction, root_causes,
                    #   sla, sla_monitor, tasks, translation, verification, voice_stt, work_orders
backend/alembic/    # Alembic DDL migrations (0001_baseline .. 0003_extensions_schema)
backend/tests/      # pytest suite (18 modules, 76 tests collected)
frontend/           # Sutra AI React 19 + Vite PWA frontend (EN/MR/HI, Citizen, Officer, Chatbot)
data/policy_updates/# Official HackFusion V2, V3, V4 & invalid_V3 live policy snapshot CSVs (20 files)
db/migrations/      # PostgreSQL + pgvector DDL, HNSW/GIN indexes, and session-GUC RLS policies
scripts/            # CSV seeder, ML trainer, verify_portal.py, verify_policy_cases.py, run_demos.py
```

## Quickstart (Local Prototype Mode — Zero External Credentials Required)

### 1. Setup & Seed

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -c backend\constraints.txt -r backend\requirements.txt
.\.venv\Scripts\python.exe scripts\seed_datasets.py --force
```

(`backend\pyproject.toml` is the authoritative dependency manifest, synchronized 1-to-1 with `backend\requirements.txt` and pinned in `backend\constraints.txt` including `scikit-learn==1.9.1` and `joblib==1.6.0` to match the committed ML artifact.)

### 2. Start Backend API & Sutra AI Frontend

```powershell
# (Optional) Rebuild Sutra AI React bundle (already prebuilt in frontend/dist)
Push-Location frontend; npm.cmd ci; npm.cmd run build; Pop-Location

# Start FastAPI (python -m uvicorn works reliably even under Windows Application Control)
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload --port 8000
```

Sutra AI React UI (`Accept: text/html`): `http://127.0.0.1:8000/` (`/citizen`, `/officer`, `/track`)  
Legacy Sutra Municipal Services Portal (`Index.html`): `http://127.0.0.1:8000/portal` (local / Docker only; separate from `https://hackfusion.in/`)  
API root (JSON clients): `http://127.0.0.1:8000/` (`Accept: application/json`)  
Swagger UI: `http://127.0.0.1:8000/docs`  
Health: `http://127.0.0.1:8000/api/health`

### 3. Run Verification & Demo Scenarios

```powershell
# Reseed active database cleanly
.\.venv\Scripts\python.exe scripts\seed_datasets.py --force

# Verify legacy portal HTML parity & FastAPI serving
.\.venv\Scripts\python.exe scripts\verify_portal.py

# Verify all 24,000 policy_cases rows across V2 / V3 / V4
.\.venv\Scripts\python.exe scripts\verify_policy_cases.py

# Lint backend and scripts
.\.venv\Scripts\python.exe -m ruff check --config backend\pyproject.toml backend scripts

# Backend tests (75 passed, 1 skipped on SQLite; set TEST_POSTGRES_URL for live PostgreSQL RLS test)
.\.venv\Scripts\python.exe -m pytest backend\tests -v

# Frontend tests & production build
Push-Location frontend; npm.cmd test; npm.cmd run build; Pop-Location

# Evaluation harness & end-to-end demo scenarios
.\.venv\Scripts\python.exe -m backend.app.evals.run_evals
.\.venv\Scripts\python.exe scripts\run_demos.py

# Alembic migrations (runs against DATABASE_URL_UNPOOLED / DATABASE_URL / local SQLite)
.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head
```

> **Note:** `mypy` and `.venv\Scripts\uvicorn.exe` are blocked by Windows Application Control in this environment; invoke Uvicorn via `.\.venv\Scripts\python.exe -m uvicorn ...` and catch static issues via `ruff` and `pytest`.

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
| `POST` | `/api/grievances/{id}/attachments` | Upload multipart evidence (PNG/JPG/WEBP/GIF/PDF/TXT, max 5 MiB; redacted when protected) |
| `GET` | `/api/grievances/{id}/attachments` | List grievance attachment metadata (masked for unauthorized viewers) |
| `GET` | `/api/grievances/{id}/attachments/{attachment_id}` | Download evidence bytes cleanly (`Content-Disposition: attachment`, RBAC-enforced) |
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
| `POST` | `/api/translate` | Real-time EN/MR/HI translation (Sarvam/Qwen/Gemini/glossary + 24h cache, RBAC-protected) |
| `POST` | `/api/chat` | Grounded citizen & officer AI assistant (prompt-injection & RBAC protected) |
| `GET` / `POST` | `/api/policies/current`, `/api/policies/activate` | Active schema rules & atomic V2/V3/V4 snapshot activation (`invalid_*` 422 rollback) |
| `POST` / `PATCH` | `/api/grievances/{id}/tasks`, `/api/tasks/{id}/transfer` | Multi-department DAG tasks & A→B→A hand-off loop halt (`D020`) |
| `POST` | `/api/grievances/{id}/verify-repair` | Before/after image EXIF/GPS & perceptual anti-spoofing verification |
| `GET` | `/api/analytics/root-causes` | Single-burst vs multi-month recurring infrastructure root-cause analysis |

## Environment Variables & Fallbacks

Copy `.env.example` to `.env` for optional cloud integrations:

- **Hybrid Database (Neon Postgres + pgvector + RLS & Automatic SQLite Fallback)**: Defaults to local SQLite (`backend/local_data/grievance_demo.db`) when `DATABASE_URL` is omitted. When linked to **Neon Lakebase Postgres** (`DATABASE_URL` pooled + `DATABASE_URL_UNPOOLED` direct for `alembic upgrade head`), `DB_FALLBACK_TO_SQLITE=true` fails over cleanly to local SQLite if the cloud endpoint is unreachable. Actor-scoped routes use `get_actor_db` to bind transaction-local `app.user_id` and `app.user_role` via `set_config(..., true)` (re-applied across `after_begin`, reset on teardown, fail-closed when untagged with no permissive `'system'` default). Set `TEST_POSTGRES_URL` to run the live PostgreSQL RLS isolation test (`test_rls_postgres.py`).
- **Real-Time Translation & Grounded Chatbot**: `/api/translate` translates complaint text, advisories, and timelines across English (`en`), Marathi (`mr`), and Hindi (`hi`) via Sarvam Translate / Qwen / Gemini with deterministic glossary fallback and 24-hour `HybridTTLCache` caching while blocking unauthorized translation of protected cases (`403`). `/api/chat` answers from live Postgres/SQLite records, active policy rules, and hotspots with prompt-injection blocking and direct `/complaints/new` intake prefill.
- **LLM & Voice Intake**: `LLM_PROVIDER=auto` selects Groq-hosted Qwen 3.8 27B (`QWEN_API_KEY` + `QWEN_BASE_URL=https://api.groq.com/openai/v1`, `QWEN_MODEL=qwen/qwen3.8-27b`) with at most 1 controlled retry; on failure it preserves the original complaint and routes to clarification / `HUMAN_REVIEW_REQUIRED` (and falls back to `mock_local_structured` when no keys are set). Voice STT uses Sarvam (`SARVAM_API_KEY`, `saaras:v4`) -> Gemini Audio (`GOOGLE_API_KEY`) -> `mock_voice_transcriber`.
- **Local Embeddings & Sensitive Guardrail**: Uses deterministic offline 384-dim `blake2b` + multilingual synonym embeddings (zero network calls/mismatch) and the local `ComplementNB` sensitive-case classifier (`backend/app/ml/artifacts/sensitive_classifier.joblib`), trained and version-verified under `scikit-learn==1.9.1` and `joblib==1.6.0` with a startup readiness check (`ensure_classifier_ready`).
- **Observability**: Sends sanitized node spans to Langfuse when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set (raw complaint text, audio payloads, and PII are scrubbed before export and never streamed via graph callbacks), otherwise writes sanitized trace JSONs locally under `backend/local_data/traces/`.
- **Cache**: Set `REDIS_URL` (e.g. `redis://localhost:6379/0`) to enable Redis-backed cache; omit to use in-memory TTL fallback.
- **Auth**: Set `JWT_SECRET` or `JWT_JWKS_URL` for production JWT validation. When `DEMO_AUTH_ENABLED=true` (default), use `X-Demo-Role: citizen | officer | officer_basic | admin` header for local testing.
