-- ==============================================================================
-- HackFusion 4.0 — Supabase PostgreSQL + pgvector Schema Migration 001
-- Preserves all source IDs from department_directory, grievance_category_master,
-- and mock_grievance_history without modification.
-- ==============================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Department Directory (20 synthetic routing entries)
CREATE TABLE IF NOT EXISTS department_directory (
    department_id TEXT PRIMARY KEY,
    department_name TEXT NOT NULL,
    service_scope TEXT NOT NULL,
    jurisdiction_type TEXT NOT NULL,
    jurisdiction_mapping TEXT NOT NULL,
    contact_email_demo TEXT NOT NULL,
    contact_channel TEXT NOT NULL,
    mock_webhook_id TEXT NOT NULL,
    is_real_contact BOOLEAN NOT NULL DEFAULT FALSE,
    notes TEXT NOT NULL,
    CONSTRAINT chk_department_non_real CHECK (is_real_contact = FALSE)
);

-- 2. Category Master (30 category/subcategory policy records — single source of truth)
CREATE TABLE IF NOT EXISTS category_master (
    category_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    responsible_department_id TEXT NOT NULL REFERENCES department_directory(department_id),
    responsible_department TEXT NOT NULL,
    default_assignee TEXT NOT NULL,
    sla_days INTEGER NOT NULL CHECK (sla_days > 0),
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    identity_hiding BOOLEAN NOT NULL DEFAULT FALSE,
    default_priority TEXT NOT NULL CHECK (default_priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    auto_resolution_allowed BOOLEAN NOT NULL DEFAULT FALSE,
    policy_note TEXT NOT NULL
);

-- 3. Historical Grievances (800 synthetic records for RAG / duplicate / SLA baseline)
CREATE TABLE IF NOT EXISTS grievance_history (
    grievance_id TEXT PRIMARY KEY,
    complaint_text TEXT NOT NULL,
    category_id TEXT NOT NULL REFERENCES category_master(category_id),
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    department_id TEXT NOT NULL REFERENCES department_directory(department_id),
    broad_location_taluka TEXT NOT NULL,
    broad_location_locality TEXT NOT NULL,
    submission_date DATE NOT NULL,
    resolution_date DATE NULL,
    status TEXT NOT NULL,
    resolution_text TEXT NULL,
    citizen_feedback TEXT NOT NULL,
    priority TEXT NOT NULL,
    sla_days INTEGER NOT NULL,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    identity_hiding BOOLEAN NOT NULL DEFAULT FALSE,
    resolution_actor TEXT NOT NULL,
    ai_auto_closed BOOLEAN NOT NULL DEFAULT FALSE,
    data_origin TEXT NOT NULL DEFAULT 'SYNTHETIC_DEMO'
);

-- 4. Active Grievances (citizen submissions & LangGraph workflow outputs)
CREATE TABLE IF NOT EXISTS grievances (
    grievance_id TEXT PRIMARY KEY,
    citizen_id TEXT NOT NULL DEFAULT 'demo-citizen',
    original_text TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    description TEXT NOT NULL,
    category_id TEXT NULL REFERENCES category_master(category_id),
    subcategory TEXT NULL,
    department_id TEXT NULL REFERENCES department_directory(department_id),
    taluka TEXT NULL,
    locality TEXT NULL,
    location TEXT NULL,
    urgency TEXT NOT NULL DEFAULT 'MEDIUM',
    priority TEXT NOT NULL DEFAULT 'MEDIUM',
    sentiment TEXT NOT NULL DEFAULT 'CONCERNED',
    affected_scope TEXT NOT NULL DEFAULT 'LOCALITY',
    confidence DOUBLE PRECISION NULL,
    confidence_level TEXT NOT NULL DEFAULT 'INVALID'
        CHECK (confidence_level IN ('HIGH', 'MEDIUM', 'LOW', 'INVALID')),
    missing_information JSONB NOT NULL DEFAULT '[]'::jsonb,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    identity_hiding BOOLEAN NOT NULL DEFAULT FALSE,
    auto_resolution_allowed BOOLEAN NOT NULL DEFAULT FALSE,
    policy_decision TEXT NOT NULL DEFAULT 'PENDING',
    policy_reason TEXT NOT NULL DEFAULT '',
    human_review_required BOOLEAN NOT NULL DEFAULT TRUE,
    citizen_confirmed BOOLEAN NOT NULL DEFAULT FALSE,
    disputed BOOLEAN NOT NULL DEFAULT FALSE,
    department_assigned TEXT NULL,
    work_order_created BOOLEAN NOT NULL DEFAULT FALSE,
    sla_days INTEGER NULL,
    submission_date TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    due_date TIMESTAMPTZ NULL,
    sla_risk TEXT NULL CHECK (sla_risk IS NULL OR sla_risk IN ('ON_TRACK', 'AT_RISK', 'OVERDUE')),
    status TEXT NOT NULL DEFAULT 'DRAFT',
    audit_event_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    retrieved_evidence_snapshot JSONB NOT NULL DEFAULT '[]'::jsonb,
    trace_id TEXT NULL,
    thread_id TEXT NULL,
    data_origin TEXT NOT NULL DEFAULT 'SYNTHETIC_DEMO',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 5. Vector Embeddings & Hybrid Search Corpus
CREATE TABLE IF NOT EXISTS grievance_embeddings (
    id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL CHECK (source_type IN ('history', 'live')),
    grievance_id TEXT NOT NULL,
    category_id TEXT NULL REFERENCES category_master(category_id),
    taluka TEXT NULL,
    locality TEXT NULL,
    submission_date DATE NULL,
    status TEXT NULL,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    redacted_summary TEXT NOT NULL,
    search_text TEXT NOT NULL,
    embedding vector(384) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. Duplicate Alerts & Non-Destructive Case Links
CREATE TABLE IF NOT EXISTS grievance_duplicates (
    id TEXT PRIMARY KEY,
    new_grievance_id TEXT NOT NULL REFERENCES grievances(grievance_id) ON DELETE CASCADE,
    related_grievance_id TEXT NOT NULL,
    related_source_type TEXT NOT NULL CHECK (related_source_type IN ('history', 'live')),
    duplicate_score DOUBLE PRECISION NOT NULL,
    text_similarity DOUBLE PRECISION NOT NULL,
    location_similarity DOUBLE PRECISION NOT NULL,
    time_proximity DOUBLE PRECISION NOT NULL,
    alert_level TEXT NOT NULL CHECK (alert_level IN ('PROBABLE_DUPLICATE', 'POSSIBLE_RELATED', 'NONE')),
    review_status TEXT NOT NULL DEFAULT 'PENDING_REVIEW',
    note TEXT NOT NULL DEFAULT 'Preserved both grievance IDs; no silent merge.',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 7. SLA Predictions (Recommendations Only)
CREATE TABLE IF NOT EXISTS sla_predictions (
    id TEXT PRIMARY KEY,
    grievance_id TEXT NOT NULL REFERENCES grievances(grievance_id) ON DELETE CASCADE,
    category_id TEXT NULL REFERENCES category_master(category_id),
    sla_days INTEGER NOT NULL,
    submission_date TIMESTAMPTZ NOT NULL,
    due_date TIMESTAMPTZ NOT NULL,
    remaining_days DOUBLE PRECISION NOT NULL,
    sla_risk TEXT NOT NULL CHECK (sla_risk IN ('ON_TRACK', 'AT_RISK', 'OVERDUE')),
    is_recommendation BOOLEAN NOT NULL DEFAULT TRUE,
    disclaimer TEXT NOT NULL DEFAULT 'Demo SLA recommendation from category_master; not verified government performance.',
    computed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 8. Officer Human Review Queue
CREATE TABLE IF NOT EXISTS review_queue (
    id TEXT PRIMARY KEY,
    grievance_id TEXT NOT NULL UNIQUE REFERENCES grievances(grievance_id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    priority TEXT NOT NULL,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    identity_hiding BOOLEAN NOT NULL DEFAULT FALSE,
    confidence DOUBLE PRECISION NULL,
    confidence_level TEXT NOT NULL,
    assigned_officer_id TEXT NULL,
    review_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (review_status IN ('PENDING', 'APPROVED', 'OVERRIDDEN', 'INFO_REQUESTED', 'ESCALATED')),
    decision_summary TEXT NULL,
    reviewed_by TEXT NULL,
    reviewed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 9. Controlled Mock Work Orders (never external email/webhook calls)
CREATE TABLE IF NOT EXISTS work_orders (
    work_order_id TEXT PRIMARY KEY,
    grievance_id TEXT NOT NULL REFERENCES grievances(grievance_id) ON DELETE CASCADE,
    department_id TEXT NOT NULL REFERENCES department_directory(department_id),
    assignee TEXT NOT NULL,
    is_simulated BOOLEAN NOT NULL DEFAULT TRUE,
    status TEXT NOT NULL DEFAULT 'SIMULATED_CREATED',
    summary TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_work_order_simulated CHECK (is_simulated = TRUE)
);

-- 10. Immutable Audit Logs (concise decision summaries only; zero private CoT)
CREATE TABLE IF NOT EXISTS audit_logs (
    event_id TEXT PRIMARY KEY,
    grievance_id TEXT NOT NULL,
    actor_type TEXT NOT NULL,
    actor_name TEXT NOT NULL,
    model_name TEXT NULL,
    action TEXT NOT NULL,
    output_summary TEXT NOT NULL,
    confidence DOUBLE PRECISION NULL,
    policy_result TEXT NULL,
    tool_name TEXT NULL,
    tool_result TEXT NULL,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 11. LangGraph Pause/Resume Checkpoints
CREATE TABLE IF NOT EXISTS graph_checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    parent_checkpoint_id TEXT NULL,
    state_json JSONB NOT NULL,
    pending_interrupt TEXT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

-- 12. Grievance Attachments (with redaction flag)
CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    grievance_id TEXT NOT NULL REFERENCES grievances(grievance_id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    storage_ref TEXT NOT NULL,
    redacted BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 13. Simulated Notifications / Mock Webhook Dispatch Log (never contacts real endpoints)
CREATE TABLE IF NOT EXISTS simulated_notifications (
    id TEXT PRIMARY KEY,
    grievance_id TEXT NOT NULL REFERENCES grievances(grievance_id) ON DELETE CASCADE,
    department_id TEXT NULL REFERENCES department_directory(department_id),
    channel TEXT NOT NULL,
    target_placeholder TEXT NOT NULL,
    mock_webhook_id TEXT NOT NULL,
    message_summary TEXT NOT NULL,
    is_simulated BOOLEAN NOT NULL DEFAULT TRUE,
    dispatched_externally BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_notif_simulated CHECK (is_simulated = TRUE AND dispatched_externally = FALSE)
);
