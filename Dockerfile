# ==============================================================================
# Stage 1: Build React/Vite frontend (Sutra AI SPA + PWA sw.js + manifest)
# ==============================================================================
FROM node:22-alpine AS frontend-builder

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

# ==============================================================================
# Stage 2: Production Python 3.12 runtime (FastAPI + built SPA, non-root user)
# Single worker ensures exactly one APScheduler SLA monitor instance runs.
# ==============================================================================
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
COPY backend/constraints.txt ./backend/constraints.txt
RUN pip install --upgrade pip \
    && pip install --no-cache-dir -c backend/constraints.txt -r backend/requirements.txt

RUN addgroup --system appuser \
    && adduser --system --ingroup appuser --no-create-home appuser

COPY backend ./backend
COPY scripts ./scripts
COPY db ./db
COPY data ./data
COPY Index.html ./
COPY ["Frontend civictriage_municipal_services_portal.html", "./"]
COPY *.csv ./
COPY --from=frontend-builder /frontend/dist ./frontend/dist

RUN mkdir -p /app/backend/local_data \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
