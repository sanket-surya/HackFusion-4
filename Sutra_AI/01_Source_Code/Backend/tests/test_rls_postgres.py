"""PostgreSQL Row Level Security (RLS) wiring and isolation verification tests."""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse, urlunparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import Grievance
from backend.app.db.session import (
    apply_postgres_rls_context,
    get_actor_db,
    get_db,
    get_session_factory,
    init_db,
    reset_postgres_rls_context,
    system_rls_context,
)
from backend.app.main import create_app
from backend.app.security.auth import ActorContext
from scripts.seed_datasets import seed_database

REPO_ROOT = Path(__file__).resolve().parents[2]
RLS_SQL_PATH = REPO_ROOT / "db" / "migrations" / "002_rls_and_indexes.sql"
INIT_SQL_PATH = REPO_ROOT / "db" / "migrations" / "001_init_schema.sql"


def _normalize_psycopg_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    return url


def _split_sql_statements(sql_text: str) -> list[str]:
    """Split a migration SQL script into top-level executable statements."""
    statements: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    lines = sql_text.splitlines()
    for line in lines:
        stripped = line.strip()
        if not in_single and not in_double and (not stripped or stripped.startswith("--")):
            continue
        for ch in line:
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            current.append(ch)
            if ch == ";" and not in_single and not in_double:
                stmt = "".join(current).strip()
                if stmt and stmt != ";":
                    statements.append(stmt)
                current = []
        current.append("\n")
    tail = "".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


class _FakePostgresSession:
    """Minimal Session stand-in that records PostgreSQL GUC calls and transactions."""

    def __init__(self) -> None:
        self.info: dict[str, object] = {}
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        self.statements: list[tuple[str, dict[str, object] | None]] = []
        self._in_tx = False
        self.closed = False

    def in_transaction(self) -> bool:
        return self._in_tx

    def begin(self) -> None:
        self._in_tx = True

    def execute(self, stmt: object, params: dict[str, object] | None = None) -> None:
        if not self._in_tx:
            self._in_tx = True
        self.statements.append((str(stmt), params))

    def rollback(self) -> None:
        self._in_tx = False

    def close(self) -> None:
        self.closed = True


def test_rls_sql_migration_has_no_permissive_system_fallback_and_forces_rls() -> None:
    sql_text = RLS_SQL_PATH.read_text(encoding="utf-8")

    # Never default missing app.user_role GUCs to 'system'.
    assert not re.search(
        r"COALESCE\([^)]*app\.user_role[^)]*system", sql_text, flags=re.IGNORECASE
    )
    assert "NULLIF(current_setting('app.user_role', true), '')" in sql_text
    assert "NULLIF(current_setting('app.user_id', true), '')" in sql_text

    expected_forced_tables = [
        "grievances",
        "review_queue",
        "work_orders",
        "audit_logs",
        "grievance_duplicates",
        "sla_predictions",
        "attachments",
        "simulated_notifications",
        "graph_checkpoints",
    ]
    for table in expected_forced_tables:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in sql_text
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in sql_text

    # officer_basic must remain read-only on review_queue updates.
    update_policy_match = re.search(
        r'CREATE POLICY "review_queue_officer_update".*?;',
        sql_text,
        flags=re.DOTALL,
    )
    assert update_policy_match is not None
    assert "officer_basic" not in update_policy_match.group(0)

    # FTS GIN index must use 'simple' to match rag.py queries.
    assert "to_tsvector('simple', search_text)" in sql_text
    assert "to_tsvector('english', search_text)" not in sql_text

    # Non-sensitive duplicates are readable by the owning citizen or officers.
    dup_policy_match = re.search(
        r'CREATE POLICY "duplicates_officer_or_owner".*?;',
        sql_text,
        flags=re.DOTALL,
    )
    assert dup_policy_match is not None
    assert "NOT g.sensitive" in dup_policy_match.group(0)
    assert "NOT g.identity_hiding" in dup_policy_match.group(0)

    ckpt_policy_match = re.search(
        r'CREATE POLICY "graph_checkpoints_officer_or_owner".*?;',
        sql_text,
        flags=re.DOTALL,
    )
    assert ckpt_policy_match is not None
    assert "citizen_id" in ckpt_policy_match.group(0)


def test_embedding_vector_type_exposes_pgvector_cosine_distance() -> None:
    from sqlalchemy import select as sa_select
    from sqlalchemy.dialects import postgresql

    from backend.app.db.models import GrievanceEmbedding

    stmt = sa_select(GrievanceEmbedding.id).order_by(
        GrievanceEmbedding.embedding.cosine_distance([0.1] * 384)
    )
    compiled = str(stmt.compile(dialect=postgresql.dialect()))
    assert "<=>" in compiled


def test_get_actor_db_binds_reapplies_across_commit_and_resets_postgres_gucs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_session = _FakePostgresSession()
    monkeypatch.setattr(
        "backend.app.db.session.get_session_factory",
        lambda *_args, **_kwargs: lambda: fake_session,
    )

    actor = ActorContext(user_id="citizen-alice", role="citizen", auth_mode="demo")
    gen: Iterator[Session] = get_actor_db(actor)  # type: ignore[arg-type]
    yielded = next(gen)
    assert yielded is fake_session
    assert fake_session.info["rls_user_id"] == "citizen-alice"
    assert fake_session.info["rls_user_role"] == "citizen"
    assert any(
        "set_config('app.user_id'" in sql
        and params == {"uid": "citizen-alice", "role": "citizen"}
        for sql, params in fake_session.statements
    )

    with pytest.raises(StopIteration):
        next(gen)
    assert "rls_user_id" not in fake_session.info
    assert "rls_user_role" not in fake_session.info
    assert fake_session.closed is True
    executed_sql = [sql for sql, _ in fake_session.statements]
    assert "RESET app.user_id" in executed_sql
    assert "RESET app.user_role" in executed_sql

    # Public/untagged dependency must fail closed with empty strings, never 'system'.
    public_session = _FakePostgresSession()
    monkeypatch.setattr(
        "backend.app.db.session.get_session_factory",
        lambda *_args, **_kwargs: lambda: public_session,
    )
    pub_gen: Iterator[Session] = get_db()
    next(pub_gen)
    assert any(
        "set_config('app.user_id'" in sql and params == {"uid": "", "role": ""}
        for sql, params in public_session.statements
    )
    with pytest.raises(StopIteration):
        next(pub_gen)

    # Verify after_begin hook re-applies app.user_id / app.user_role after mid-request commit().
    db_path = tmp_path / "rls_hook.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    get_settings.cache_clear()
    init_db()
    factory = get_session_factory()
    executed_after_begin: list[tuple[str, dict[str, object]]] = []

    class _SpyDialectConnection:
        dialect = SimpleNamespace(name="postgresql")

        def execute(self, stmt: object, params: dict[str, object]) -> None:
            executed_after_begin.append((str(stmt), dict(params)))

    with factory() as real_session:
        apply_postgres_rls_context(real_session, user_id="citizen-bob", role="citizen")
        from backend.app.db.session import _apply_rls_after_begin

        _apply_rls_after_begin(real_session, None, _SpyDialectConnection())  # type: ignore[arg-type]
        real_session.commit()
        _apply_rls_after_begin(real_session, None, _SpyDialectConnection())  # type: ignore[arg-type]
        with system_rls_context(real_session):
            _apply_rls_after_begin(real_session, None, _SpyDialectConnection())  # type: ignore[arg-type]
        reset_postgres_rls_context(real_session)

    assert executed_after_begin[0][1] == {"uid": "citizen-bob", "role": "citizen"}
    assert executed_after_begin[1][1] == {"uid": "citizen-bob", "role": "citizen"}
    assert executed_after_begin[2][1] == {"uid": "system", "role": "system"}


def test_actor_scoped_routes_do_not_bypass_get_actor_db() -> None:
    actor_route_files = [
        "audit.py",
        "grievances.py",
        "intake.py",
        "operations.py",
        "review_queue.py",
        "traces.py",
        "work_orders.py",
    ]
    routes_dir = REPO_ROOT / "backend" / "app" / "api" / "routes"
    for filename in actor_route_files:
        source = (routes_dir / filename).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "Depends" and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Name) and arg.id == "get_db":
                        raise AssertionError(
                            f"{filename} injects get_db instead of get_actor_db"
                        )


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="Live PostgreSQL RLS verification requires TEST_POSTGRES_URL.",
)
def test_postgres_rls_enforces_citizen_isolation_even_without_route_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_admin_url = os.environ["TEST_POSTGRES_URL"].strip()
    admin_url = _normalize_psycopg_url(raw_admin_url)

    monkeypatch.setenv("DATABASE_URL", admin_url)
    monkeypatch.setenv("LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    get_settings.cache_clear()

    admin_settings = get_settings()
    admin_factory = get_session_factory(admin_settings)

    # Apply SQL migrations and additive columns as Postgres admin, then grant access to a
    # non-superuser NOSUPERUSER NOBYPASSRLS role so PostgreSQL actually enforces RLS.
    init_sql = INIT_SQL_PATH.read_text(encoding="utf-8")
    rls_sql = RLS_SQL_PATH.read_text(encoding="utf-8")
    with admin_factory() as admin_session:
        for stmt in _split_sql_statements(init_sql):
            admin_session.execute(text(stmt))
        admin_session.commit()

    init_db(admin_settings)

    with admin_factory() as admin_session:
        for stmt in _split_sql_statements(rls_sql):
            admin_session.execute(text(stmt))
        admin_session.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sutra_app') THEN
                        CREATE ROLE sutra_app NOSUPERUSER NOCREATEDB NOCREATEROLE
                            NOBYPASSRLS LOGIN PASSWORD 'sutra_app_pass';
                    END IF;
                END
                $$;
                """
            )
        )
        admin_session.execute(text("GRANT USAGE ON SCHEMA public TO sutra_app"))
        admin_session.execute(
            text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO sutra_app")
        )
        admin_session.execute(
            text("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sutra_app")
        )
        admin_session.commit()

    with admin_factory() as seed_session, system_rls_context(seed_session):
        seed_database(seed_session, settings=admin_settings)

    parsed = urlparse(admin_url)
    netloc_host = parsed.hostname or "localhost"
    if parsed.port:
        netloc_host = f"{netloc_host}:{parsed.port}"
    app_url = urlunparse(parsed._replace(netloc=f"sutra_app:sutra_app_pass@{netloc_host}"))

    monkeypatch.setenv("DATABASE_URL", app_url)
    get_settings.cache_clear()
    app_settings = get_settings()
    app_factory = get_session_factory(app_settings)

    # Clean up test fixtures if database already existed.
    with admin_factory() as cleanup_session:
        cleanup_session.execute(
            text(
                "DELETE FROM grievances "
                "WHERE grievance_id IN ('RLS-CIT-A-1', 'RLS-CIT-B-1', 'RLS-SPOOF-1')"
            )
        )
        cleanup_session.commit()

    with app_factory() as sess_a:
        apply_postgres_rls_context(sess_a, user_id="citizen-a", role="citizen")
        sess_a.add(
            Grievance(
                grievance_id="RLS-CIT-A-1",
                citizen_id="citizen-a",
                original_text="Water leakage outside ward 4 dispensary.",
                department_id="D01",
                status="ROUTED",
            )
        )
        sess_a.commit()
        reset_postgres_rls_context(sess_a)

    with app_factory() as sess_b:
        apply_postgres_rls_context(sess_b, user_id="citizen-b", role="citizen")
        sess_b.add(
            Grievance(
                grievance_id="RLS-CIT-B-1",
                citizen_id="citizen-b",
                original_text="Private domestic harassment complaint near market.",
                department_id="D02",
                sensitive=True,
                status="HUMAN_REVIEW",
            )
        )
        sess_b.commit()
        reset_postgres_rls_context(sess_b)

    # 1. Untagged session fails closed (0 rows visible).
    with app_factory() as anon_sess:
        apply_postgres_rls_context(anon_sess, user_id="", role="")
        visible = anon_sess.execute(
            text("SELECT grievance_id FROM grievances WHERE grievance_id LIKE 'RLS-%'")
        ).scalars().all()
        assert visible == []
        reset_postgres_rls_context(anon_sess)

    # 2. Citizen A running an UNFILTERED SELECT still cannot see Citizen B's row!
    with app_factory() as read_a:
        apply_postgres_rls_context(read_a, user_id="citizen-a", role="citizen")
        visible_a = read_a.execute(
            text("SELECT grievance_id FROM grievances WHERE grievance_id LIKE 'RLS-%'")
        ).scalars().all()
        assert visible_a == ["RLS-CIT-A-1"]
        reset_postgres_rls_context(read_a)

    # 3. Citizen A cannot spoof Citizen B on INSERT at the DB policy level.
    with app_factory() as spoof_a:
        apply_postgres_rls_context(spoof_a, user_id="citizen-a", role="citizen")
        spoof_a.add(
            Grievance(
                grievance_id="RLS-SPOOF-1",
                citizen_id="citizen-b",
                original_text="Attempted cross-tenant insert.",
                status="ROUTED",
            )
        )
        with pytest.raises(SQLAlchemyError):
            spoof_a.commit()
        spoof_a.rollback()
        reset_postgres_rls_context(spoof_a)

    # 4. FastAPI TestClient end-to-end enforces RLS alongside route checks.
    app = create_app()
    with TestClient(app) as client:
        res_a_other = client.get(
            "/api/grievances/RLS-CIT-B-1",
            headers={"X-Demo-Actor": "citizen-a", "X-Demo-Role": "citizen"},
        )
        assert res_a_other.status_code == 404

        res_a_list = client.get(
            "/api/grievances",
            headers={"X-Demo-Actor": "citizen-a", "X-Demo-Role": "citizen"},
        )
        assert res_a_list.status_code == 200
        ids_a = {item["grievance_id"] for item in res_a_list.json()}
        assert "RLS-CIT-A-1" in ids_a
        assert "RLS-CIT-B-1" not in ids_a

        res_officer_b = client.get(
            "/api/grievances/RLS-CIT-B-1",
            headers={"X-Demo-Actor": "officer-1", "X-Demo-Role": "officer"},
        )
        assert res_officer_b.status_code == 200
