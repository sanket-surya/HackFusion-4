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
COPY Index.html ./
COPY "Frontend civictriage_municipal_services_portal.html" ./
COPY *.csv ./

RUN mkdir -p /app/backend/local_data \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
