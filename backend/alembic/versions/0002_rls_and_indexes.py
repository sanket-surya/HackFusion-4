"""Apply PostgreSQL pgvector HNSW, simple GIN FTS, safe view, and RLS policies."""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from backend.app.db.session import apply_postgres_rls_migration

revision: str = "0002_rls_and_indexes"
down_revision: str | Sequence[str] | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        apply_postgres_rls_migration(bind)


def downgrade() -> None:
    # RLS policies and views are managed idempotently by 002_rls_and_indexes.sql.
    pass
