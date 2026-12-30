# Sutra AI — Deployment & Windows 11 Local Execution Guide

## Architecture
- **`app`** (multi-stage Docker image):
  - Stage 1 (`node:22-alpine`): builds `frontend/dist` (React/Vite SPA + PWA `sw.js` + `manifest.webmanifest`).
  - Stage 2 (`python:3.12-slim`, non-root `appuser`): serves FastAPI (`/api/*`), built React SPA (`/login`, `/citizen`, `/complaints`, `/track`, `/drafts`, `/officer`), `/sw.js`, `/manifest.webmanifest`, legacy `/portal`, startup-validated `ComplementNB` guardrail, in-memory TTL cache, and single-worker APScheduler SLA monitor (`--workers 1`).
- **`postgres`** (`pgvector/pgvector:pg16`): Local PostgreSQL + pgvector database with `FORCE ROW LEVEL SECURITY` bound to `127.0.0.1:5432` only (never exposed publicly).
- **No Redis required**: Sutra AI intentionally runs with in-memory TTL caching and a single-worker APScheduler instance.
- **Production database**: Use your **Neon PostgreSQL** pooled `DATABASE_URL` and unpooled `DATABASE_URL_UNPOOLED` for Alembic migrations. Do **not** run local `postgres` against production Neon data.

## Windows 11 Local Run (Without Docker)
```powershell
# 1. Backend (serves API + built frontend/dist on port 8000)
cd frontend; npm.cmd ci; npm.cmd run build; cd ..
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 1

# 2. Optional Frontend Dev Server (hot reload + /api proxy on port 5173)
cd frontend; npm.cmd run dev
```

## Windows 11 Local Run (With Docker Desktop)
1. Install and start **Docker Desktop for Windows** (WSL2 backend enabled).
2. Copy `.env.example` to `.env` and populate required values:
   - `APP_ENV=production`
   - `DEMO_AUTH_ENABLED=false`
   - `DB_FALLBACK_TO_SQLITE=false`
   - `JWT_SECRET` (random 32+ chars; generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`)
   - `POSTGRES_PASSWORD` (strong password)
   - Optional AI/observability/email keys: `QWEN_API_KEY`, `GOOGLE_API_KEY`, `SARVAM_API_KEY`, `LANGFUSE_*`, `EMAIL_PROVIDER`, `SMTP_*` / `RESEND_API_KEY`
3. Build and start:
   ```powershell
   docker compose up --build -d
   docker compose ps
   ```
4. Verify health:
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8000/api/health
   ```
   Confirm:
   - `checks.db.backend == "postgresql_pgvector"`
   - `checks.sensitive_classifier.status == "ok"`
   - `deployment_readiness.production_hardened == true`
5. Run Alembic migrations (`0001_baseline` → `0005_extensions_v1_to_v7`):
   ```powershell
   docker compose exec app alembic -c backend/alembic.ini upgrade head
   ```
6. Provision the initial administrator account (no hardcoded password exists):
   ```powershell
   docker compose exec app python scripts/create_admin.py --email admin@your-city.gov --name "District Admin"
   ```
7. Verify persistence across restart:
   ```powershell
   docker compose restart app
   Invoke-RestMethod http://127.0.0.1:8000/api/health
   ```

## Production Deployment Checklist (Render / Railway / Fly.io / Cloud VM)
1. Build directly from root [Dockerfile](Dockerfile) (includes frontend build stage + non-root runtime).
2. Set `APP_ENV=production`, `DEMO_AUTH_ENABLED=false`, `DB_FALLBACK_TO_SQLITE=false`.
3. Provide **Neon PostgreSQL** `DATABASE_URL` (pooled) and `DATABASE_URL_UNPOOLED` (direct migrations).
4. Set a strong 32+ char `JWT_SECRET` and restrict `CORS_ORIGINS` to your exact HTTPS origin(s).
5. Run **single worker / single replica** (`--workers 1`) so only one APScheduler SLA monitor executes.
6. Back up Neon before running `alembic -c backend/alembic.ini upgrade head`.
7. Run `python scripts/create_admin.py` once to create the initial admin user.
8. Configure `EMAIL_PROVIDER` (`smtp` or `resend`) and verify with a test sandbox mailbox before public launch.
9. Never commit `.env`, `.neon`, API keys, or `backend/local_data/`.

## Migration & Rollback Safety
```powershell
# Backup before upgrading
docker compose exec postgres pg_dump -U hackfusion hackfusion > backup.sql
# Upgrade schema
docker compose exec app alembic -c backend/alembic.ini upgrade head
# Rollback if ever needed
Get-Content backup.sql | docker compose exec -T postgres psql -U hackfusion hackfusion
```
