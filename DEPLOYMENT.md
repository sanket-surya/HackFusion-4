# Sutra AI — Docker Compose Linux Deployment Guide

## Stack
- **`postgres`** (`pgvector/pgvector:pg16`): Primary PostgreSQL + pgvector database with `FORCE ROW LEVEL SECURITY` (`0001_baseline` → `0002_rls_and_indexes` → `0003_auth_and_universal_catalog`).
- **`redis`** (`redis:7-alpine`): Cache and distributed coordination store.
- **`app`** (non-root `python:3.12-slim`): FastAPI backend serving REST API (`/api/*`), built React SPA (`frontend/dist`), legacy `/portal`, APScheduler SLA monitor, and startup-validated `ComplementNB` ML classifier.
- **`frontend`** (`nginx`): Static SPA reverse proxy on port `3000`.

## Quick Start (Production-Hardened Local Docker)
1. Copy `.env.example` to `.env` and fill in secrets:
   - Set `APP_ENV=production`
   - Set `DEMO_AUTH_ENABLED=false`
   - Set a strong random `JWT_SECRET` (32+ chars)
   - Set `POSTGRES_PASSWORD` (strong password)
   - Optionally set `QWEN_API_KEY`, `GOOGLE_API_KEY`, `SARVAM_API_KEY`, `LANGFUSE_*`
2. Build and launch the Linux containers:
   ```bash
   docker compose up --build -d
   ```
3. Verify health:
   ```bash
   curl http://localhost:8000/api/health
   ```
   Confirm:
   - `checks.db.backend == "postgresql_pgvector"`
   - `checks.sensitive_classifier.status == "ok"`
   - `deployment_readiness.production_hardened == true`
4. Provision the **initial administrator** (no default password exists):
   ```bash
   docker compose exec app python scripts/create_admin.py --email admin@your-city.gov --name "District Admin"
   ```
5. Apply future migrations safely (always back up Postgres first!):
   ```bash
   docker compose exec postgres pg_dump -U hackfusion hackfusion > backup_$(date +%Y%m%d).sql
   docker compose exec app alembic -c backend/alembic.ini upgrade head
   ```
6. Rollback procedure:
   ```bash
   docker compose exec -T postgres psql -U hackfusion hackfusion < backup_YYYYMMDD.sql
   ```

## Security Checklist
- Never commit `.env`, `.neon`, API keys, or `backend/local_data/`.
- Always set `DEMO_AUTH_ENABLED=false` in production so `X-Demo-Role` headers are rejected (`401`).
- Terminate TLS/HTTPS at your reverse proxy (Caddy/Traefik/Nginx/Cloud load balancer).
- Restrict `CORS_ORIGINS` to your deployed frontend origin(s).
