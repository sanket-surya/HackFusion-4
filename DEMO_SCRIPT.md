# HackFusion 4.0 — Live Demo Script

> **Backend stack:** FastAPI · LangGraph · Langfuse (OTEL) · SQLAlchemy 2.0 · SQLite (demo) / PostgreSQL+pgvector (prod)

---

## 0 · Start the server

```powershell
# From project root
Set-Location C:\Users\Asus\Desktop\HackFusion-4.0\HackFusion-4.0
.\.venv\Scripts\activate
uvicorn backend.app.main:app --reload --port 8000
```

Expected startup output:
```
INFO  SLA monitor started (interval=15 min)
INFO  Uvicorn running on http://127.0.0.1:8000
```

---

## 1 · Health check — all sub-systems

```bash
curl -s http://127.0.0.1:8000/api/health | python -m json.tool
```

Look for:
```json
{
  "status": "healthy",
  "checks": {
    "db": { "status": "ok", "latency_ms": "<5", "seeded_counts": { "categories": 30, "departments": 20, "history": 800 } },
    "llm": { "status": "ok", "mode": "mock", "circuit_breaker": "CLOSED" },
    "langfuse": { "status": "ok", "mode": "mock_local" },
    "sla_monitor": { "status": "ok", "last_run": "...", "overdue_count": 0 }
  }
}
```

---

## 2 · Scenario A — Routine complaint: auto-routed → work order created

### Step 1: Draft intake
```bash
curl -s -X POST http://127.0.0.1:8000/api/intake/draft \
  -H "Content-Type: application/json" \
  -H "X-Demo-Role: citizen" \
  -d '{
    "complaint_text": "The road near Pathrad bus stop has a large pothole causing accidents for two-wheelers. Please fix urgently.",
    "language": "en",
    "location_hint": "Pathrad"
  }' | python -m json.tool
```

Expected key fields:
```json
{
  "category_id": "C001",
  "subcategory": "Pothole / Road Surface Damage",
  "urgency": "HIGH",
  "sentiment": "URGENT",
  "confidence": "HIGH",
  "human_review_required": false,
  "duplicate_alert": null
}
```

Copy the returned `grievance_id`.

### Step 2: Confirm → work order
```bash
curl -s -X POST http://127.0.0.1:8000/api/intake/confirm/<grievance_id> \
  -H "X-Demo-Role: citizen" | python -m json.tool
```

Expected:
```json
{
  "status": "SUBMITTED",
  "work_order_created": true,
  "assigned_department": "Public Works Department"
}
```

---

## 3 · Scenario B — Sensitive case: human review required, body redacted

```bash
curl -s -X POST http://127.0.0.1:8000/api/intake/draft \
  -H "Content-Type: application/json" \
  -H "X-Demo-Role: citizen" \
  -d '{
    "complaint_text": "A woman in my neighbourhood is facing repeated harassment and threats from local goons. She is afraid to report openly. Please help confidentially.",
    "language": "en"
  }' | python -m json.tool
```

Expected:
```json
{
  "category_id": "C017",
  "subcategory": "Women Safety",
  "human_review_required": true,
  "work_order_created": false,
  "identity_protected": true,
  "description": "[REDACTED – sensitive case pending officer review]"
}
```

> **Note:** No work order is auto-created. An officer must review via `GET /api/officer/queue` using `X-Demo-Role: officer`.

---

## 4 · Scenario C — Marathi input: transliteration + classification

```bash
curl -s -X POST http://127.0.0.1:8000/api/intake/draft \
  -H "Content-Type: application/json" \
  -H "X-Demo-Role: citizen" \
  -d '{
    "complaint_text": "आमच्या वॉर्डमध्ये गटार तुंबले आहे आणि पाणी रस्त्यावर येत आहे. कृपया त्वरित उपाय करा.",
    "language": "mr",
    "location_hint": "Nanded"
  }' | python -m json.tool
```

Expected: `category_id: "C008"` (Drainage / Blocked Drain), language auto-detected as `mr`, Devanagari terms transliterated before classification.

---

## 5 · Scenario D — Duplicate detection

Submit two similar pothole complaints for the same locality:

```bash
# First complaint
curl -s -X POST http://127.0.0.1:8000/api/intake/draft \
  -H "Content-Type: application/json" \
  -H "X-Demo-Role: citizen" \
  -d '{"complaint_text": "Big pothole on main road near Degloor market, vehicles are damaged.", "location_hint": "Degloor"}' \
  | python -m json.tool

# Second complaint (similar text, same area)
curl -s -X POST http://127.0.0.1:8000/api/intake/draft \
  -H "Content-Type: application/json" \
  -H "X-Demo-Role: citizen" \
  -d '{"complaint_text": "Pothole on the main road at Degloor market is damaging vehicles. No action taken.", "location_hint": "Degloor"}' \
  | python -m json.tool
```

Second response includes:
```json
{
  "duplicate_alert": {
    "type": "PROBABLE_DUPLICATE",
    "similar_grievance_id": "<first_id>",
    "similarity_score": 0.91
  }
}
```

> Both grievances are **preserved** — duplicates are flagged, never merged or deleted.

---

## 6 · Officer dashboard

```bash
# View pending human-review queue
curl -s http://127.0.0.1:8000/api/officer/queue \
  -H "X-Demo-Role: officer" | python -m json.tool

# View hotspot analytics
curl -s http://127.0.0.1:8000/api/operations/hotspots \
  -H "X-Demo-Role: officer" | python -m json.tool

# SLA overdue report
curl -s http://127.0.0.1:8000/api/operations/sla-report \
  -H "X-Demo-Role: officer" | python -m json.tool
```

---

## 7 · Langfuse observability trace

```bash
curl -s http://127.0.0.1:8000/api/traces/<grievance_id> \
  -H "X-Demo-Role: officer" | python -m json.tool
```

Returns full LangGraph trace: nodes visited, LLM tokens, Langfuse span IDs, circuit breaker state.

---

## 8 · Admin: audit log

```bash
curl -s "http://127.0.0.1:8000/api/admin/audit?limit=20" \
  -H "X-Demo-Role: admin" | python -m json.tool
```

---

## 9 · Circuit breaker demo (LLM fault tolerance)

Set `LLM_PROVIDER=gemini` with an invalid API key → trigger 3 failures → observe `circuit_breaker: OPEN` in `/api/health` → system auto-falls back to local structured extractor without downtime.

---

## Rubric coverage checklist

| Criterion | Coverage |
|---|---|
| Real-World Problem (20%) | Nanded district civic grievances, 30 categories, 800 historical records |
| Technical + 6 Powers (20%) | LangGraph multi-node, Langfuse OTEL, circuit breaker, SLA monitor, pgvector semantic search |
| Innovation (15%) | Devanagari transliteration, identity-hiding for sensitive cases, vector duplicate detection |
| Feasibility + Datasets (15%) | 3 official CSVs seeded, deterministic mock mode, SQLite demo → PostgreSQL prod |
| Security + Privacy (10%) | JWT auth, role-based access, body redaction for sensitive cases, audit log |
| Accessibility (10%) | Marathi/Hindi input support, language detection, multilingual keyword hints |
| Observability + Demo (10%) | `/api/health` sub-system checks, Langfuse traces, this demo script |
