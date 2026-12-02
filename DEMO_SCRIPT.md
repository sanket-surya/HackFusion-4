# HackFusion 4.0 — Live Demo Script

> **Backend stack:** FastAPI · Unified LangGraph (`interrupt()` / `Command`) · Langfuse v5 (OTEL + Prompt Registry) · SQLAlchemy 2.0 + Alembic · Neon PostgreSQL (`pgvector` + FTS RRF) / SQLite demo

---

## 0 · Start the server

```powershell
Set-Location C:\Users\Asus\Desktop\HackFusion-4.0\HackFusion-4.0
.\.venv\Scripts\python.exe scripts\seed_datasets.py
.\.venv\Scripts\uvicorn.exe backend.app.main:app --reload --port 8000
```

Expected startup output:
```
INFO  SLA monitor started (interval=15 min).
INFO  Uvicorn running on http://127.0.0.1:8000
```

---

## 1 · Health check — all sub-systems

```bash
curl -s http://127.0.0.1:8000/api/health | python -m json.tool
```

Actual shape returned:
```json
{
  "status": "ok",
  "checks": {
    "db": { "status": "ok", "latency_ms": 1.2, "seeded_counts": { "categories": 30, "departments": 20, "history_records": 800, "active_grievances": 0 } },
    "llm_provider": { "status": "ok", "provider": "mock_local_structured", "circuit_breaker": "CLOSED", "providers": {} },
    "cache": { "status": "ok", "mode": "in_memory_ttl_fallback" },
    "langfuse": { "status": "ok", "mode": "local_json_fallback" },
    "sla_monitor": { "status": "ok", "running": true, "overdue_count": 0 }
  }
}
```

---

## 2 · Scenario A — Routine complaint: draft → confirm → simulated work order

### Step 1: Draft intake (pauses on LangGraph `interrupt()`)
```bash
curl -s -X POST http://127.0.0.1:8000/api/intake/draft \
  -H "Content-Type: application/json" \
  -H "X-Demo-Role: citizen" \
  -d '{
    "complaint_text": "There is a pothole near Pathrad. Two-wheelers are having difficulty passing.",
    "language": "en",
    "location_hint": "Pathrad"
  }' | python -m json.tool
```

Copy the returned `thread_id` and `grievance_id` (`category_id: "C001"`, `confidence_level: "HIGH"`, `confirmation_required: true`).

### Step 2: Citizen confirmation (`Command(resume=...)`)
```bash
curl -s -X POST http://127.0.0.1:8000/api/grievances \
  -H "Content-Type: application/json" \
  -H "X-Demo-Role: citizen" \
  -d '{
    "thread_id": "<thread_id>",
    "citizen_confirmed": true
  }' | python -m json.tool
```

Expected key fields:
```json
{
  "policy_decision": "ROUTINE_ELIGIBLE",
  "status": "SIMULATED_WORK_ORDER_CREATED",
  "work_order_created": true,
  "department_id": "D001",
  "department_assigned": "Public Works Department (Roads)"
}
```

### Step 3: Citizen status timeline tracking
```bash
curl -s http://127.0.0.1:8000/api/intake/status/<grievance_id> \
  -H "X-Demo-Role: citizen" | python -m json.tool
```

---

## 3 · Scenario B — Sensitive case: mandatory human review + public redaction

```bash
# Step 1: Draft
curl -s -X POST http://127.0.0.1:8000/api/intake/draft \
  -H "Content-Type: application/json" \
  -d '{"complaint_text": "I want to confidentially report a women-safety concern near Main Chowk.", "language": "en"}' \
  | python -m json.tool

# Step 2: Confirm submission (replace <thread_id>)
curl -s -X POST http://127.0.0.1:8000/api/grievances \
  -H "Content-Type: application/json" \
  -d '{"thread_id": "<thread_id>", "citizen_confirmed": true}' \
  | python -m json.tool
```

Expected: `category_id: "C017"`, `sensitive: true`, `identity_hiding: true`, `policy_decision: "HUMAN_REVIEW_REQUIRED"`, `work_order_created: false`.

Verify public redaction (`X-Demo-Role: citizen`):
```bash
curl -s http://127.0.0.1:8000/api/grievances/<sensitive_grievance_id> \
  -H "X-Demo-Role: citizen" | python -m json.tool
```
Returns `redacted_for_viewer: true`, `[PROTECTED LOCATION]`, and masked text/audit/status timeline.

---

## 4 · Scenario C — Voice & Marathi multilingual intake

```bash
# Voice intake with transcript or base64 audio
curl -s -X POST http://127.0.0.1:8000/api/intake/voice \
  -H "Content-Type: application/json" \
  -d '{
    "audio_filename": "marathi_drain.wav",
    "transcript_override": "आमच्या वॉर्डमध्ये गटार तुंबले आहे आणि पाणी साचले आहे.",
    "language": "mr",
    "location_hint": "Pathrad"
  }' | python -m json.tool
```

Expected: `language: "mr"`, `category_id: "C008"`, clean Devanagari `description` preserved alongside accurate classification.

---

## 5 · Scenario D — Duplicate detection + cluster surge (IDs preserved)

Submit the same complaint twice directly to `POST /api/grievances`:
```bash
curl -s -X POST http://127.0.0.1:8000/api/grievances \
  -H "Content-Type: application/json" \
  -d '{"original_text": "The drainage problem near Jamb has happened again.", "citizen_confirmed": true}' \
  | python -m json.tool

curl -s -X POST http://127.0.0.1:8000/api/grievances \
  -H "Content-Type: application/json" \
  -d '{"original_text": "The drainage problem near Jamb has happened again.", "citizen_confirmed": true}' \
  | python -m json.tool
```

Second response has `duplicate_score >= 0.85`, `policy_decision: "DUPLICATE_ALERT_HUMAN_REVIEW"`, `work_order_created: false`, and both grievance IDs preserved in `possible_duplicates`.

---

## 6 · Officer dashboard, analytics & work orders

```bash
# Human-review queue (includes AI sentiment & affected_scope)
curl -s http://127.0.0.1:8000/api/review-queue -H "X-Demo-Role: officer" | python -m json.tool

# Officer approve -> issues simulated WorkOrder
curl -s -X POST http://127.0.0.1:8000/api/review-queue/<item_id>/action \
  -H "Content-Type: application/json" \
  -H "X-Demo-Role: officer" \
  -d '{"action": "APPROVE", "decision_summary": "Verified and approved for dispatch."}' \
  | python -m json.tool

# Incident clusters & simulated notifications
curl -s http://127.0.0.1:8000/api/incidents -H "X-Demo-Role: officer" | python -m json.tool
curl -s http://127.0.0.1:8000/api/notifications -H "X-Demo-Role: officer" | python -m json.tool

# Hotspot analytics & operational KPIs
curl -s http://127.0.0.1:8000/api/analytics/hotspots | python -m json.tool
curl -s http://127.0.0.1:8000/api/operations/metrics | python -m json.tool
```

---

## 7 · Langfuse observability traces & audit log

```bash
# Lookup by either trace_id (trace-...) OR grievance_id (GRV-...)
curl -s http://127.0.0.1:8000/api/traces/<grievance_id> \
  -H "X-Demo-Role: officer" | python -m json.tool

# Global audit log (officer/admin)
curl -s "http://127.0.0.1:8000/api/audit-logs?limit=20" \
  -H "X-Demo-Role: officer" | python -m json.tool
```

---

## 8 · Evaluation harness & tests

```powershell
.\.venv\Scripts\python.exe -m backend.app.evals.run_evals
.\.venv\Scripts\python.exe scripts\run_demos.py
.\.venv\Scripts\python.exe -m pytest backend\tests -v
```
