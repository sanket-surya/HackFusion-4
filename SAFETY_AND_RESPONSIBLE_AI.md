# Safety, Privacy, and Responsible AI Design

Every safety guarantee in HackFusion 4.0 is implemented in deterministic Python backend code (`backend/app/policy/`, `backend/app/ml/sensitive_classifier.py`, `backend/app/services/redaction.py`, `backend/app/graph/nodes/`, `backend/app/api/routes/`) rather than relying solely on LLM prompts.

## Enforced Deterministic Invariants

1. **No Hard-Coded Sensitive Category IDs**: `evaluate_policy_gate` queries `category_master` from the database at runtime for `sensitive`, `identity_hiding`, `auto_resolution_allowed`, `sla_days`, and `responsible_department_id`.
2. **Sensitive & Identity-Hiding Protection**:
   - Categories with `sensitive=true` or `identity_hiding=true` (such as `C010`, `C017`, `C018`, `C026`, `C030`) always receive `policy_decision = "HUMAN_REVIEW_REQUIRED"`.
   - `work_order_created` is strictly `false`; `human_review_node` logs `tool_result = "BLOCKED_BY_POLICY_HUMAN_REVIEW_REQUIRED"`.
   - Sensitive grievances are never auto-closed (`auto_resolution_allowed=false`; verified `0` rows in `mock_grievance_history` violate this).
   - Dedicated ML guardrail (`backend/app/ml/sensitive_classifier.py`, `ML_SENSITIVE_CLASSIFIER_FLAG`): if complaint text is flagged by the trained `ComplementNB` classifier (`p >= 0.45`), `evaluate_policy_gate` overrides even a routine `category_id` (`C001`) to `HUMAN_REVIEW_REQUIRED` (`work_order_created=false`) and enables public redaction.
3. **Confidence Contract Enforcement**:
   - `evaluate_confidence` rejects `bool`, `None`, `NaN`, `Inf`, non-numeric strings, `< 0.0`, and `> 1.0` as `INVALID`.
   - `HIGH` (`0.85–1.00`), `MEDIUM` (`0.70–0.84` -> officer review recommended), `LOW` (`0.00–0.69` -> human review required), `INVALID` -> human review required.
4. **Disputed & Missing Information Handling**:
   - Any grievance marked `disputed=true` (at submission or later via `PATCH /api/grievances/{id}/status`) immediately routes to `HUMAN_REVIEW_REQUIRED` and opens a pending `review_queue` entry.
   - Missing critical fields (`description` or non-sensitive `location`) prevent routine automated routing.
5. **No Automatic Rejection or Liability Determination**:
   - The AI workflow never rejects a complaint or assigns legal liability. Every citizen input becomes a tracked record or clarification/review request.
6. **Evidence-Only RAG & Non-Binding Predictions**:
   - Every RAG item returned by `/api/grievances` carries `evidence_notice = "Supporting evidence only. Not a final decision."`.
   - Every SLA prediction carries `is_recommendation = true` and a disclaimer noting it is derived from `category_master` rather than verified government performance.
7. **Non-Destructive Duplicate Handling**:
   - Both the newly submitted `grievance_id` and any matched historical/live ID remain separate database rows. Duplicate alerts create rows in `grievance_duplicates` without merging or deleting records.
8. **Public Projection Redaction**:
   - `redact_grievance_text` and `redact_location` mask `original_text`, `description`, `location`, `taluka`, and `locality` whenever `(sensitive or identity_hiding)` is true and `X-Demo-Role` is `citizen` / public.
   - `/api/review-queue` and global `/api/audit-logs` enforce `403 Forbidden` for non-officer roles.
9. **Zero Synthetic External Contact Execution**:
   - Department validation verifies `is_real_contact=false` on every department row. No HTTP webhook, SMTP email, or SMS client is wired to department contacts.
10. **Zero Chain-of-Thought Exposure**:
    - Traces and `audit_logs` store concise decision summaries (`concise_rationale`, `policy_reason`, `decision_summary`) only. Automated tests verify no chain-of-thought markers appear in traces or audit logs.
