"""Add Phase 5 tables for Extensions 01-07."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_extensions_v1_to_v7"
down_revision = "0004_email_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "policy_snapshots",
        sa.Column("version", sa.String(length=16), primary_key=True),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("rules_json", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("activated_by", sa.String(length=128), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "security_events",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="HIGH"),
        sa.Column("actor_user_id", sa.String(length=128), nullable=True),
        sa.Column("actor_role", sa.String(length=32), nullable=True),
        sa.Column("grievance_id", sa.String(length=32), nullable=True),
        sa.Column("triggers_json", sa.JSON(), nullable=False),
        sa.Column("action_taken", sa.String(length=64), nullable=False, server_default="BLOCKED"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "grievance_tasks",
        sa.Column("task_id", sa.String(length=64), primary_key=True),
        sa.Column(
            "grievance_id",
            sa.String(length=32),
            sa.ForeignKey("grievances.grievance_id"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column(
            "department_id",
            sa.String(length=16),
            sa.ForeignKey("department_directory.department_id"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="READY"),
        sa.Column("assigned_to", sa.String(length=128), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "task_dependencies",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "grievance_id",
            sa.String(length=32),
            sa.ForeignKey("grievances.grievance_id"),
            nullable=False,
        ),
        sa.Column(
            "task_id",
            sa.String(length=64),
            sa.ForeignKey("grievance_tasks.task_id"),
            nullable=False,
        ),
        sa.Column(
            "depends_on_task_id",
            sa.String(length=64),
            sa.ForeignKey("grievance_tasks.task_id"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("task_id", "depends_on_task_id", name="uq_task_dependency_edge"),
    )
    op.create_table(
        "evidence_verifications",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "grievance_id",
            sa.String(length=32),
            sa.ForeignKey("grievances.grievance_id"),
            nullable=False,
        ),
        sa.Column("before_attachment_id", sa.String(length=64), nullable=True),
        sa.Column("after_attachment_id", sa.String(length=64), nullable=True),
        sa.Column("sha256_duplicate", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("perceptual_duplicate", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("gps_distance_km", sa.Float(), nullable=True),
        sa.Column("exif_warning", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("flags_json", sa.JSON(), nullable=False),
        sa.Column(
            "verdict",
            sa.String(length=32),
            nullable=False,
            server_default="NEEDS_HUMAN_REVIEW",
        ),
        sa.Column("reviewed_by", sa.String(length=128), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "offline_sync_receipts",
        sa.Column("client_request_id", sa.String(length=128), primary_key=True),
        sa.Column("grievance_id", sa.String(length=32), nullable=False),
        sa.Column("citizen_id", sa.String(length=128), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "citizen_followups",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "grievance_id",
            sa.String(length=32),
            sa.ForeignKey("grievances.grievance_id"),
            nullable=False,
        ),
        sa.Column("citizen_id", sa.String(length=128), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="AWAITING_RESPONSE",
        ),
        sa.Column("reminder_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("timeout_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("response_text", sa.Text(), nullable=True),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "escalation_tiers",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "grievance_id",
            sa.String(length=32),
            sa.ForeignKey("grievances.grievance_id"),
            nullable=False,
        ),
        sa.Column("tier_level", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("tier_label", sa.String(length=64), nullable=False),
        sa.Column("escalated_from_role", sa.String(length=32), nullable=False),
        sa.Column("escalated_to_role", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("previous_status", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("triggered_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    for tbl in (
        "escalation_tiers",
        "citizen_followups",
        "offline_sync_receipts",
        "evidence_verifications",
        "task_dependencies",
        "grievance_tasks",
        "security_events",
        "policy_snapshots",
    ):
        op.drop_table(tbl)
