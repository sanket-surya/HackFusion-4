-- ==============================================================================
-- HackFusion 4.0 — Indexes, Full-Text Search, Public Safe View & Neon GUC RLS
-- ==============================================================================

-- Hybrid RAG & Operational Indexes
CREATE INDEX IF NOT EXISTS idx_grievance_history_cat_loc
    ON grievance_history (category_id, broad_location_taluka, broad_location_locality, submission_date DESC);

CREATE INDEX IF NOT EXISTS idx_grievance_embeddings_vector
    ON grievance_embeddings USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS idx_grievance_embeddings_fts
    ON grievance_embeddings USING gin (to_tsvector('english', search_text));

CREATE INDEX IF NOT EXISTS idx_grievance_embeddings_filters
    ON grievance_embeddings (category_id, taluka, locality, submission_date DESC);

CREATE INDEX IF NOT EXISTS idx_grievances_status_created
    ON grievances (status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_grievance_duplicates_new
    ON grievance_duplicates (new_grievance_id);

CREATE INDEX IF NOT EXISTS idx_audit_logs_grievance_ts
    ON audit_logs (grievance_id, timestamp ASC);

CREATE INDEX IF NOT EXISTS idx_audit_logs_timestamp
    ON audit_logs (timestamp DESC);

CREATE INDEX IF NOT EXISTS idx_review_queue_status
    ON review_queue (review_status, created_at DESC);

-- Public-safe projection: masks complaint text when sensitive OR identity_hiding
CREATE OR REPLACE VIEW public_grievance_summary AS
SELECT
    grievance_id,
    CASE
        WHEN sensitive OR identity_hiding THEN '[REDACTED — PROTECTED SENSITIVE GRIEVANCE]'
        ELSE description
    END AS public_description,
    category_id,
    subcategory,
    department_id,
    CASE
        WHEN sensitive OR identity_hiding THEN '[PROTECTED]'
        ELSE COALESCE(taluka, location, '')
    END AS broad_location,
    priority,
    confidence,
    confidence_level,
    sensitive,
    identity_hiding,
    policy_decision,
    human_review_required,
    status,
    sla_risk,
    due_date,
    data_origin,
    created_at
FROM grievances;

-- Enable Row Level Security using Neon-compatible transaction-local session GUCs
-- FastAPI / DB session sets: SET LOCAL app.user_id = '...'; SET LOCAL app.user_role = '...';
ALTER TABLE grievances ENABLE ROW LEVEL SECURITY;
ALTER TABLE review_queue ENABLE ROW LEVEL SECURITY;
ALTER TABLE work_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE grievance_duplicates ENABLE ROW LEVEL SECURITY;
ALTER TABLE sla_predictions ENABLE ROW LEVEL SECURITY;
ALTER TABLE attachments ENABLE ROW LEVEL SECURITY;

-- Reference catalogs are readable by all roles
ALTER TABLE category_master ENABLE ROW LEVEL SECURITY;
ALTER TABLE department_directory ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "catalog_read_category" ON category_master;
CREATE POLICY "catalog_read_category" ON category_master
    FOR SELECT USING (TRUE);

DROP POLICY IF EXISTS "catalog_read_department" ON department_directory;
CREATE POLICY "catalog_read_department" ON department_directory
    FOR SELECT USING (TRUE);

-- Citizens see only their own grievances; officers/admins (or system backend) see all
DROP POLICY IF EXISTS "grievances_citizen_select" ON grievances;
CREATE POLICY "grievances_citizen_select" ON grievances
    FOR SELECT USING (
        citizen_id = COALESCE(NULLIF(current_setting('app.user_id', true), ''), '')
        OR COALESCE(NULLIF(current_setting('app.user_role', true), ''), 'system') IN ('officer', 'admin', 'system')
    );

DROP POLICY IF EXISTS "grievances_citizen_insert" ON grievances;
CREATE POLICY "grievances_citizen_insert" ON grievances
    FOR INSERT WITH CHECK (
        citizen_id = COALESCE(NULLIF(current_setting('app.user_id', true), ''), '')
        OR COALESCE(NULLIF(current_setting('app.user_role', true), ''), 'system') IN ('officer', 'admin', 'system')
    );

-- Sensitive & review tables restricted to officers/admins/system
DROP POLICY IF EXISTS "review_queue_officer_only" ON review_queue;
CREATE POLICY "review_queue_officer_only" ON review_queue
    FOR ALL USING (
        COALESCE(NULLIF(current_setting('app.user_role', true), ''), 'system') IN ('officer', 'admin', 'system')
    );

DROP POLICY IF EXISTS "work_orders_officer_or_owner" ON work_orders;
CREATE POLICY "work_orders_officer_or_owner" ON work_orders
    FOR SELECT USING (
        COALESCE(NULLIF(current_setting('app.user_role', true), ''), 'system') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = work_orders.grievance_id
              AND g.citizen_id = COALESCE(NULLIF(current_setting('app.user_id', true), ''), '')
        )
    );

DROP POLICY IF EXISTS "audit_logs_officer_or_owner" ON audit_logs;
CREATE POLICY "audit_logs_officer_or_owner" ON audit_logs
    FOR SELECT USING (
        COALESCE(NULLIF(current_setting('app.user_role', true), ''), 'system') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = audit_logs.grievance_id
              AND g.citizen_id = COALESCE(NULLIF(current_setting('app.user_id', true), ''), '')
        )
    );

DROP POLICY IF EXISTS "duplicates_officer_only" ON grievance_duplicates;
CREATE POLICY "duplicates_officer_only" ON grievance_duplicates
    FOR SELECT USING (
        COALESCE(NULLIF(current_setting('app.user_role', true), ''), 'system') IN ('officer', 'admin', 'system')
    );

DROP POLICY IF EXISTS "sla_officer_or_owner" ON sla_predictions;
CREATE POLICY "sla_officer_or_owner" ON sla_predictions
    FOR SELECT USING (
        COALESCE(NULLIF(current_setting('app.user_role', true), ''), 'system') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = sla_predictions.grievance_id
              AND g.citizen_id = COALESCE(NULLIF(current_setting('app.user_id', true), ''), '')
        )
    );

DROP POLICY IF EXISTS "attachments_officer_or_owner" ON attachments;
CREATE POLICY "attachments_officer_or_owner" ON attachments
    FOR SELECT USING (
        COALESCE(NULLIF(current_setting('app.user_role', true), ''), 'system') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = attachments.grievance_id
              AND g.citizen_id = COALESCE(NULLIF(current_setting('app.user_id', true), ''), '')
        )
    );
