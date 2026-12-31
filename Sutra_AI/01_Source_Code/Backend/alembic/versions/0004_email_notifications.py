"""Add email_notifications and notification_preferences tables (Phase 4)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_email_notifications"
down_revision = "0003_auth_and_universal_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "email_notifications",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("recipient_email", sa.String(length=255), nullable=False),
        sa.Column("recipient_user_id", sa.String(length=64), nullable=True),
        sa.Column("recipient_role", sa.String(length=32), nullable=False, server_default="citizen"),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("grievance_id", sa.String(length=32), nullable=True),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="en"),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("is_sensitive", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="disabled"),
        sa.Column(
            "delivery_status", sa.String(length=32), nullable=False, server_default="PENDING"
        ),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_email_notifications_idempotency_key",
        "email_notifications",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index(
        "ix_email_notifications_recipient_email", "email_notifications", ["recipient_email"]
    )
    op.create_index(
        "ix_email_notifications_recipient_user_id", "email_notifications", ["recipient_user_id"]
    )
    op.create_index(
        "ix_email_notifications_event_type", "email_notifications", ["event_type"]
    )
    op.create_index(
        "ix_email_notifications_grievance_id", "email_notifications", ["grievance_id"]
    )
    op.create_index(
        "ix_email_notifications_delivery_status", "email_notifications", ["delivery_status"]
    )

    op.create_table(
        "notification_preferences",
        sa.Column(
            "user_id",
            sa.String(length=64),
            sa.ForeignKey("users.user_id"),
            primary_key=True,
        ),
        sa.Column("email_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status_updates", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sla_and_escalations", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="en"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("notification_preferences")
    op.drop_table("email_notifications")
