-- ==============================================================================
-- HackFusion 4.0 — Core Indexes, Full-Text Search, Public Safe View & Fail-Closed RLS
-- ==============================================================================

-- Hybrid RAG & Operational Indexes
CREATE INDEX IF NOT EXISTS idx_grievance_history_cat_loc
    ON grievance_history (category_id, broad_location_taluka, broad_location_locality, submission_date DESC);

CREATE INDEX IF NOT EXISTS idx_grievance_embeddings_vector
    ON grievance_embeddings USING hnsw (embedding vector_cosine_ops);

DROP INDEX IF EXISTS idx_grievance_embeddings_fts;
CREATE INDEX IF NOT EXISTS idx_grievance_embeddings_fts
    ON grievance_embeddings USING gin (to_tsvector('simple', search_text));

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

-- Enable and force Row Level Security using transaction-local PostgreSQL session GUCs.
-- FastAPI / DB session executes set_config('app.user_id', ..., true) &
-- set_config('app.user_role', ..., true). Untagged sessions fail closed (empty role).
ALTER TABLE grievances ENABLE ROW LEVEL SECURITY;
ALTER TABLE grievances FORCE ROW LEVEL SECURITY;
ALTER TABLE review_queue ENABLE ROW LEVEL SECURITY;
ALTER TABLE review_queue FORCE ROW LEVEL SECURITY;
ALTER TABLE work_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE work_orders FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs FORCE ROW LEVEL SECURITY;
ALTER TABLE grievance_duplicates ENABLE ROW LEVEL SECURITY;
ALTER TABLE grievance_duplicates FORCE ROW LEVEL SECURITY;
ALTER TABLE sla_predictions ENABLE ROW LEVEL SECURITY;
ALTER TABLE sla_predictions FORCE ROW LEVEL SECURITY;
ALTER TABLE attachments ENABLE ROW LEVEL SECURITY;
ALTER TABLE attachments FORCE ROW LEVEL SECURITY;
ALTER TABLE simulated_notifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE simulated_notifications FORCE ROW LEVEL SECURITY;
ALTER TABLE graph_checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE graph_checkpoints FORCE ROW LEVEL SECURITY;

-- Reference catalogs are readable by all roles
ALTER TABLE category_master ENABLE ROW LEVEL SECURITY;
ALTER TABLE department_directory ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "catalog_read_category" ON category_master;
CREATE POLICY "catalog_read_category" ON category_master
    FOR SELECT USING (TRUE);

DROP POLICY IF EXISTS "catalog_read_department" ON department_directory;
CREATE POLICY "catalog_read_department" ON department_directory
    FOR SELECT USING (TRUE);

-- Citizens see/modify only their own grievances; officers/admins/system see all.
-- Untagged connections (empty app.user_role) fail closed and match zero rows.
DROP POLICY IF EXISTS "grievances_citizen_select" ON grievances;
CREATE POLICY "grievances_citizen_select" ON grievances
    FOR SELECT USING (
        citizen_id = NULLIF(current_setting('app.user_id', true), '')
        OR NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'officer_basic', 'admin', 'system')
    );

DROP POLICY IF EXISTS "grievances_citizen_insert" ON grievances;
CREATE POLICY "grievances_citizen_insert" ON grievances
    FOR INSERT WITH CHECK (
        citizen_id = NULLIF(current_setting('app.user_id', true), '')
        OR NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
    );

DROP POLICY IF EXISTS "grievances_citizen_update" ON grievances;
CREATE POLICY "grievances_citizen_update" ON grievances
    FOR UPDATE USING (
        citizen_id = NULLIF(current_setting('app.user_id', true), '')
        OR NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
    ) WITH CHECK (
        citizen_id = NULLIF(current_setting('app.user_id', true), '')
        OR NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
    );

-- Review queue: basic officers can SELECT only; full officers/admins/system mutate
DROP POLICY IF EXISTS "review_queue_officer_only" ON review_queue;
DROP POLICY IF EXISTS "review_queue_officer_select" ON review_queue;
CREATE POLICY "review_queue_officer_select" ON review_queue
    FOR SELECT USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'officer_basic', 'admin', 'system')
    );

DROP POLICY IF EXISTS "review_queue_owner_or_officer_insert" ON review_queue;
CREATE POLICY "review_queue_owner_or_officer_insert" ON review_queue
    FOR INSERT WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = review_queue.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "review_queue_officer_update" ON review_queue;
CREATE POLICY "review_queue_officer_update" ON review_queue
    FOR UPDATE USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
    ) WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
    );

DROP POLICY IF EXISTS "work_orders_officer_or_owner" ON work_orders;
CREATE POLICY "work_orders_officer_or_owner" ON work_orders
    FOR SELECT USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'officer_basic', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = work_orders.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "work_orders_officer_or_owner_insert" ON work_orders;
CREATE POLICY "work_orders_officer_or_owner_insert" ON work_orders
    FOR INSERT WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = work_orders.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "audit_logs_officer_or_owner" ON audit_logs;
CREATE POLICY "audit_logs_officer_or_owner" ON audit_logs
    FOR SELECT USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = audit_logs.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
              AND NOT g.sensitive
              AND NOT g.identity_hiding
        )
    );

DROP POLICY IF EXISTS "audit_logs_insert" ON audit_logs;
CREATE POLICY "audit_logs_insert" ON audit_logs
    FOR INSERT WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = audit_logs.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "duplicates_officer_only" ON grievance_duplicates;
DROP POLICY IF EXISTS "duplicates_officer_or_owner" ON grievance_duplicates;
CREATE POLICY "duplicates_officer_or_owner" ON grievance_duplicates
    FOR SELECT USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'officer_basic', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = grievance_duplicates.new_grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
              AND NOT g.sensitive
              AND NOT g.identity_hiding
        )
    );

DROP POLICY IF EXISTS "duplicates_insert" ON grievance_duplicates;
CREATE POLICY "duplicates_insert" ON grievance_duplicates
    FOR INSERT WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = grievance_duplicates.new_grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "sla_officer_or_owner" ON sla_predictions;
CREATE POLICY "sla_officer_or_owner" ON sla_predictions
    FOR SELECT USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'officer_basic', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = sla_predictions.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "sla_insert" ON sla_predictions;
CREATE POLICY "sla_insert" ON sla_predictions
    FOR INSERT WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = sla_predictions.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "attachments_officer_or_owner" ON attachments;
CREATE POLICY "attachments_officer_or_owner" ON attachments
    FOR SELECT USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'officer_basic', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = attachments.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "attachments_insert" ON attachments;
CREATE POLICY "attachments_insert" ON attachments
    FOR INSERT WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = attachments.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "notifications_officer_only" ON simulated_notifications;
CREATE POLICY "notifications_officer_only" ON simulated_notifications
    FOR SELECT USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'officer_basic', 'admin', 'system')
    );

DROP POLICY IF EXISTS "notifications_insert" ON simulated_notifications;
CREATE POLICY "notifications_insert" ON simulated_notifications
    FOR INSERT WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR EXISTS (
            SELECT 1 FROM grievances g
            WHERE g.grievance_id = simulated_notifications.grievance_id
              AND g.citizen_id = NULLIF(current_setting('app.user_id', true), '')
        )
    );

DROP POLICY IF EXISTS "graph_checkpoints_officer_or_owner" ON graph_checkpoints;
CREATE POLICY "graph_checkpoints_officer_or_owner" ON graph_checkpoints
    FOR ALL USING (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR (
            state_json::jsonb ->> 'citizen_id' = NULLIF(current_setting('app.user_id', true), '')
        )
    ) WITH CHECK (
        NULLIF(current_setting('app.user_role', true), '') IN ('officer', 'admin', 'system')
        OR (
            state_json::jsonb ->> 'citizen_id' = NULLIF(current_setting('app.user_id', true), '')
        )
    );
