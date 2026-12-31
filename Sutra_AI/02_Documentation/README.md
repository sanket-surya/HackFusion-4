# Sutra AI (सूत्र AI) — HackFusion 4.0 Submission

**Agentic AI Civic Grievance Redressal & Officer Decision-Support Platform**
Multilingual (**English, Hindi, Marathi**), database-driven, privacy-safe civic grievance portal with **all 7 HackFusion 4.0 extensions**, live **PostgreSQL + pgvector RAG**, **ComplementNB** sensitive-case guardrail, **Groq Qwen** LLM, **Sarvam STT**, **Resend Email**, **Twilio WhatsApp**, **Langfuse tracing**, and an interactive **Leaflet Nanded District hotspot map**.

> **Important Note:** All datasets, department contacts, and SLAs in this prototype are synthetic HackFusion 4.0 demonstration artifacts. External credentials (`.env`, API keys, DB URLs) are **excluded** from this submission for security.

---

## 1. Key Features (Root System)
- **Role-Based Portals & Auth:** Separate **Citizen**, **Officer**, and **Administrator** portals with bcrypt/hashed passwords, JWT Bearer auth, token revocation (`revoked_tokens`), and RBAC.
- **Dynamic, Database-Driven Routing:** Zero hardcoded departments/categories — reads live `department_directory`, `category_master`, and `department_capabilities`. Admins can register new departments/categories/services live without restarts.
- **Multilingual AI Intake & Voice:** Text and voice intake in **English, Hindi, and Marathi** via **Sarvam STT (`saaras:v4`)** + **Groq Qwen** structured extraction + mandatory citizen confirmation (LangGraph `interrupt`/resume).
- **Grounded AI Civic Chatbot:** Context-aware multilingual assistant reading the **live active `PolicySnapshot`**, DB catalog, and role-checked tracking records, with one-click **`File this complaint →`** prefill.
- **Sensitive-Case Guardrail (`ComplementNB` v1.0.0):** Local offline `233 KB` model (`~6.5 ms` CPU) + recall-first negation guard + independent deterministic safety rules. Sensitive cases are redacted in UI, audit logs, traces, email, and WhatsApp — **never auto-closed**.
- **Hybrid RAG & Non-Destructive Duplicate Detection:** 100% local **API-key-free** `384-dim` `blake2b` multilingual embeddings + **PostgreSQL `pgvector` (HNSW)** + **GIN `tsvector` RRF**. Never merges or drops duplicate IDs; links them as `INC-...` clusters.
- **Real Notifications & Observability:** Event-driven post-commit **Email (`Resend`)**, **WhatsApp (`Twilio`)**, and **Langfuse OpenTelemetry** trace links.

---

## 2. All 7 Extensions Implemented
1. **Ext 01 — Zero-Restart Live Policy Snapshots (V1–V4):** Official Policy Update Lab (`data/policy_updates/V2..V4`, all `4/4` `invalid_V3` CSVs rejected). Instant activation & rollback via `/officer/settings`.
2. **Ext 02 — Prompt-Injection & Privilege-Escalation Protection:** Regex & delimiter guard across chatbot/intake/RAG + backend `TOOL_ROLE_MATRIX` enforcement (`POST /api/extensions/tool-check`).
3. **Ext 03 — Multi-Department Task DAGs & Loop Detection:** Create dependent cross-department tasks, reject circular dependencies, block premature completion, track live progress (`/officer/dependencies`).
4. **Ext 04 — Before/After Repair Photo Verification & Anti-Spoofing:** SHA-256 reuse, perceptual hash distance, EXIF, and GPS checks flagging `SUSPICIOUS` / `NEEDS_HUMAN_REVIEW` / `VERIFIED` (`/officer/verification`).
5. **Ext 05 — Offline PWA & Silent-Citizen Handling:** Service worker shell (`sw.js`), idempotent offline sync queue (`offline_sync_receipts`), follow-up reminders & timeout sweep (`/drafts`, `/api/extensions/followups`).
6. **Ext 06 — Recurring Root-Cause Analytics:** Real DB aggregations by area, department, category, and infrastructure hotspots + interactive **Leaflet Nanded District Map** (`/officer/hotspots`).
7. **Ext 07 — Dispute Reopening & Multi-Tier Escalation:** Citizen dispute/reopening (`/track`) and policy-driven supervisor/senior escalation tiers (`/officer/escalations`).

---

## 3. Technology Stack
- **Frontend:** React 19, Vite 8, React Router 7, Tailwind CSS 4, `i18next` (`en`/`hi`/`mr`), Leaflet (OpenStreetMap), Lucide Icons.
- **Backend:** Python 3.12, FastAPI, LangGraph, SQLAlchemy 2, Alembic (`0005_extensions_v1_to_v7`), APScheduler, `httpx`, GZipMiddleware.
- **Database:** PostgreSQL 16 + `pgvector` (Neon cloud / local Docker) with automatic SQLite offline fallback.
- **AI / ML:** Groq Qwen (`qwen/qwen3.8-27b`), Gemini fallback (`gemini-3.5-flash-lite`), Sarvam STT (`saaras:v4`), local `scikit-learn 1.9.1` `ComplementNB` (`233 KB`), local `384-dim` `blake2b` embeddings.
- **Notifications & Observability:** Resend Email API, Twilio WhatsApp REST API, Langfuse SDK.
- **Deployment:** 2-stage non-root `Dockerfile`, hardened Redis-free `docker-compose.yml` (`--workers 1`).

---

## 4. Verified Results Summary
- **Live System Smoke Check (Docker):** **`29 / 29 PASS`** (all 20 root routes + all 7 extensions `HTTP 200`).
- **Backend Tests:** `test_sensitive_classifier.py` + `test_whatsapp.py` + `test_phase5_extensions.py` → **`27 passed`**; `test_improvements.py` + `email`/`chat` tests passing.
- **Frontend Tests & Build:** `node --test tests/data.test.js` → **`3 / 3 passed`**; Vite production build clean with Leaflet (`192.6 KB` gzip JS).
- **ML Training & Tuning (`GridSearchCV`, 29.0s, 29.0 MB peak RAM):**
  - Kept `ComplementNB v1.0.0` (`PR-AUC 0.8949`, `ROC-AUC 0.9251`, `F2 0.8468`, **`19/20` multilingual probes, `0 FN`**) over tuned linear candidates that missed `3` safety probes.
  - RAG leave-one-out: `Hit@1 = 1.0`, `MRR = 1.0` (`7.8 ms` hybrid re-rank); duplicate weights `(0.60, 0.25, 0.15)` kept for best paraphrase recall.
- **Live Notifications Verified:** Resend Email (**`2 SENT`**) and Twilio WhatsApp (**`SENT`**, SIDs verified).

---

## 5. Folder Structure
- `01_Source_Code/` — `Frontend/`, `Backend/`, `Database/`, `Other_Files/` (Docker, scripts, `.env.example`, `run.bat`)
- `02_Documentation/` — `README.md`, `Project_Overview.pdf`, `Architecture_Diagram.png`
- `03_Demo/Screenshots/` — Portal screenshots (`en`, `hi`, `mr`)
- `04_Test_Cases/` — `Test_Cases.pdf`, `Sample_Test_Data/` (3 official CSVs + `policy_updates/` lab)
- `05_Presentation/` — `Project_Presentation.pptx`
- `06_Setup_Instructions/` — `Installation_Guide.md`, `Requirements.txt`, `Environment_Configuration.md`

---

## 6. External Credentials & Honest Limitations
- **External API keys required for live cloud features:** `QWEN_API_KEY` (Groq LLM), `SARVAM_API_KEY` (Voice STT/Translate), `GOOGLE_API_KEY` (optional Gemini fallback), `RESEND_API_KEY` (Email; free tier delivers to verified signup email only until custom domain is verified), `TWILIO_*` (WhatsApp; trial accounts restrict outbound text to Twilio blueprints/`ContentSid`), `LANGFUSE_*` (optional tracing). All degrade gracefully to clearly labelled local/offline fallbacks.
- **Known minor limitations:** Small synthetic English ML dataset (`61` templates, `0` Devanagari rows); hash-based embeddings have lower cross-lingual similarity than heavy neural models; chatbot/intake neutralize prompt injections in-flight without writing to `security_events` (only `/api/extensions/tool-check` logs there); `Escalations` UI lists `PENDING` `review_queue` items only; in-memory cache/rate limiter is single-worker (`--workers 1`).
