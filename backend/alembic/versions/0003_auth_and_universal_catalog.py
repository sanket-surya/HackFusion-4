"""Add users, revoked_tokens, department_capabilities, grievance_assignments tables.

Revision ID: 0003_auth_and_universal_catalog
Revises: 0002_rls_and_indexes
Create Date: 2026-12-30
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from backend.app.db.models import Base
from backend.app.db.session import _ensure_additive_columns

revision: str = "0003_auth_and_universal_catalog"
down_revision: str | Sequence[str] | None = "0002_rls_and_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)
    _ensure_additive_columns(bind)


def downgrade() -> None:
    pass
