"""Database engine, SQLite/PostgreSQL session factory, and schema initialization."""

from __future__ import annotations

import logging
import re
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from urllib.parse import urlparse

from fastapi import Depends
from sqlalchemy import Connection, Engine, Transaction, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import PROJECT_ROOT, Settings, get_settings
from backend.app.db.models import Base
from backend.app.security.auth import ActorContext, get_actor_context

_logger = logging.getLogger(__name__)
_engine_cache: dict[str, Engine] = {}
_sessionmaker_cache: dict[str, sessionmaker[Session]] = {}
_resolved_runtime_urls: dict[tuple[str, str, bool], str] = {}
_fallback_reasons: dict[tuple[str, str, bool], str] = {}
_CREDENTIAL_URL_RE = re.compile(r"://[^/@\s]+@")


def _safe_host_label(url: str) -> str:
    try:
        parsed = urlparse(url)
        return parsed.hostname or "postgresql"
    except Exception:
        return "postgresql"


def _redact_db_error(exc: Exception, url: str) -> str:
    msg = _CREDENTIAL_URL_RE.sub("://[REDACTED]@", str(exc))
    if "@" in url:
        creds = url.split("://", 1)[-1].split("@", 1)[0]
        if creds:
            msg = msg.replace(creds, "[REDACTED]")
    return msg[:200]


def _build_engine_kwargs(url: str) -> dict[str, object]:
    """Configure SQLite pragmas or standard PostgreSQL connection pooling options."""
    kwargs: dict[str, object] = {"pool_pre_ping": True, "future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        return kwargs

    host = (urlparse(url).hostname or "").lower()
    connect_args: dict[str, object] = {
        "connect_timeout": 20,
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    }
    if "-pooler." in host:
        connect_args["prepare_threshold"] = None

    kwargs["pool_recycle"] = 120
    kwargs["pool_size"] = 5
    kwargs["max_overflow"] = 10
    kwargs["connect_args"] = connect_args
    return kwargs


def resolve_active_database_url(settings: Settings | None = None) -> str:
    """Resolve active runtime DB URL; fail over to local SQLite if Postgres is unreachable."""
    cfg = settings or get_settings()
    configured = cfg.resolved_database_url
    fallback_url = cfg.fallback_sqlite_url
    cache_key = (configured, fallback_url, bool(cfg.db_fallback_to_sqlite))

    if cache_key in _resolved_runtime_urls:
        return _resolved_runtime_urls[cache_key]

    if not configured.startswith("postgresql") or not cfg.db_fallback_to_sqlite:
        _resolved_runtime_urls[cache_key] = configured
        return configured

    probe_engine: Engine | None = None
    try:
        probe_engine = create_engine(configured, **_build_engine_kwargs(configured))
        with probe_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        _engine_cache[configured] = probe_engine
        _resolved_runtime_urls[cache_key] = configured
        _fallback_reasons.pop(cache_key, None)
        return configured
    except Exception as exc:
        if probe_engine is not None:
            probe_engine.dispose()
        reason = (
            f"PostgreSQL ({_safe_host_label(configured)}) unreachable "
            f"({_redact_db_error(exc, configured)}); fell back to local SQLite."
        )
        _logger.warning(reason)
        _resolved_runtime_urls[cache_key] = fallback_url
        _fallback_reasons[cache_key] = reason
        return fallback_url


def get_db_runtime_info(settings: Settings | None = None) -> dict[str, object]:
    """Return configured vs active database mode and whether SQLite boot fallback is active."""
    cfg = settings or get_settings()
    configured = cfg.resolved_database_url
    fallback_url = cfg.fallback_sqlite_url
    cache_key = (configured, fallback_url, bool(cfg.db_fallback_to_sqlite))
    active = resolve_active_database_url(cfg)
    reason = _fallback_reasons.get(cache_key)
    is_pg = active.startswith("postgresql")
    return {
        "configured_backend": (
            "postgresql_pgvector" if configured.startswith("postgresql") else "sqlite"
        ),
        "active_backend": "postgresql_pgvector" if is_pg else "sqlite_local_fallback",
        "fallback_active": bool(configured.startswith("postgresql") and not is_pg),
        "fallback_reason": reason,
    }


def get_engine(settings: Settings | None = None) -> Engine:
    """Create or return a cached SQLAlchemy engine for the resolved runtime DB URL."""
    cfg = settings or get_settings()
    url = resolve_active_database_url(cfg)
    if url in _engine_cache:
        return _engine_cache[url]

    engine = create_engine(url, **_build_engine_kwargs(url))

    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection: object, _record: object) -> None:
            cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    _engine_cache[url] = engine
    return engine


def get_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    """Return a cached SQLAlchemy sessionmaker."""
    cfg = settings or get_settings()
    url = resolve_active_database_url(cfg)
    if url not in _sessionmaker_cache:
        engine = get_engine(cfg)
        _sessionmaker_cache[url] = sessionmaker(
            bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
        )
    return _sessionmaker_cache[url]


def _ensure_additive_columns(engine: Engine) -> None:
    """Safely add newly introduced columns to existing local SQLite or Postgres databases."""
    inspector = inspect(engine)
    if not inspector.has_table("grievances"):
        return

    json_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
    ts_type = "TIMESTAMPTZ" if engine.dialect.name == "postgresql" else "DATETIME"
    alter_statements: list[str] = []

    if inspector.has_table("department_directory"):
        dept_cols = {col["name"] for col in inspector.get_columns("department_directory")}
        if "is_active" not in dept_cols:
            alter_statements.append(
                "ALTER TABLE department_directory ADD COLUMN is_active "
                "BOOLEAN NOT NULL DEFAULT TRUE"
            )

    if inspector.has_table("category_master"):
        cat_cols = {col["name"] for col in inspector.get_columns("category_master")}
        if "is_active" not in cat_cols:
            alter_statements.append(
                "ALTER TABLE category_master ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE"
            )

    grievance_cols = {col["name"] for col in inspector.get_columns("grievances")}
    for col_name, ddl in (
        (
            "sentiment",
            "ALTER TABLE grievances ADD COLUMN sentiment VARCHAR(32) NOT NULL DEFAULT 'CONCERNED'",
        ),
        (
            "affected_scope",
            "ALTER TABLE grievances ADD COLUMN affected_scope "
            "VARCHAR(32) NOT NULL DEFAULT 'LOCALITY'",
        ),
        (
            "retrieved_evidence_snapshot",
            f"ALTER TABLE grievances ADD COLUMN retrieved_evidence_snapshot "
            f"{json_type} NOT NULL DEFAULT '[]'",
        ),
    ):
        if col_name not in grievance_cols:
            alter_statements.append(ddl)

    if inspector.has_table("audit_logs"):
        audit_cols = {col["name"] for col in inspector.get_columns("audit_logs")}
        if "model_name" not in audit_cols:
            alter_statements.append("ALTER TABLE audit_logs ADD COLUMN model_name VARCHAR(128)")

    if inspector.has_table("attachments"):
        att_cols = {col["name"] for col in inspector.get_columns("attachments")}
        for col_name, ddl in (
            ("sha256_hash", "ALTER TABLE attachments ADD COLUMN sha256_hash VARCHAR(64)"),
            ("perceptual_hash", "ALTER TABLE attachments ADD COLUMN perceptual_hash VARCHAR(64)"),
            (
                "evidence_role",
                "ALTER TABLE attachments ADD COLUMN evidence_role "
                "VARCHAR(32) NOT NULL DEFAULT 'citizen'",
            ),
            ("captured_at", f"ALTER TABLE attachments ADD COLUMN captured_at {ts_type}"),
            ("gps_lat", "ALTER TABLE attachments ADD COLUMN gps_lat FLOAT"),
            ("gps_lon", "ALTER TABLE attachments ADD COLUMN gps_lon FLOAT"),
            ("width", "ALTER TABLE attachments ADD COLUMN width INTEGER"),
            ("height", "ALTER TABLE attachments ADD COLUMN height INTEGER"),
            (
                "exif_metadata",
                f"ALTER TABLE attachments ADD COLUMN exif_metadata {json_type} "
                "NOT NULL DEFAULT '{}'",
            ),
        ):
            if col_name not in att_cols:
                alter_statements.append(ddl)

    if alter_statements:
        with engine.begin() as conn:
            for stmt in alter_statements:
                conn.execute(text(stmt))


def split_sql_statements(sql_text: str) -> list[str]:
    """Split a migration SQL script into top-level executable statements cleanly."""
    statements: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    for line in sql_text.splitlines():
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


def apply_postgres_rls_migration(conn: Connection) -> None:
    """Execute idempotent PostgreSQL index, FTS, view, and RLS SQL migration."""
    if conn.dialect.name != "postgresql":
        return
    rls_sql_path = PROJECT_ROOT / "db" / "migrations" / "002_rls_and_indexes.sql"
    if not rls_sql_path.is_file():
        return
    sql_text = rls_sql_path.read_text(encoding="utf-8")
    for stmt in split_sql_statements(sql_text):
        conn.execute(text(stmt))


def init_db(settings: Settings | None = None) -> None:
    """Create pgvector extension, tables, and initial PostgreSQL RLS/indexes cleanly."""
    cfg = settings or get_settings()
    active_url = resolve_active_database_url(cfg)
    engine = get_engine(cfg)
    is_pg = engine.dialect.name == "postgresql"

    ddl_engine = engine
    temp_ddl_engine: Engine | None = None
    if is_pg:
        mig_url = cfg.resolved_migration_database_url
        if mig_url and mig_url != active_url:
            temp_ddl_engine = create_engine(mig_url, **_build_engine_kwargs(mig_url))
            ddl_engine = temp_ddl_engine

    try:
        if is_pg:
            with ddl_engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(bind=ddl_engine)
        _ensure_additive_columns(ddl_engine)
        if is_pg:
            with ddl_engine.begin() as conn:
                rls_enabled = bool(
                    conn.execute(
                        text(
                            "SELECT relrowsecurity FROM pg_class "
                            "WHERE relname = 'grievances' LIMIT 1"
                        )
                    ).scalar()
                )
                if not rls_enabled:
                    try:
                        apply_postgres_rls_migration(conn)
                    except Exception as exc:
                        logging.getLogger(__name__).warning(
                            "Skipped auto-applying 002_rls_and_indexes.sql (%s)", exc
                        )
    finally:
        if temp_ddl_engine is not None:
            temp_ddl_engine.dispose()


@event.listens_for(Session, "after_begin")
def _apply_rls_after_begin(
    session: Session, _transaction: Transaction, connection: Connection
) -> None:
    """Propagate transaction-local RLS GUCs on every transaction begun in PostgreSQL."""
    if connection.dialect.name != "postgresql":
        return
    user_id = str(session.info.get("rls_user_id", "") or "")
    user_role = str(session.info.get("rls_user_role", "") or "")
    connection.execute(
        text(
            "SELECT set_config('app.user_id', :uid, true), "
            "set_config('app.user_role', :role, true)"
        ),
        {"uid": user_id, "role": user_role},
    )


def apply_postgres_rls_context(session: Session, *, user_id: str, role: str) -> None:
    """Bind request or system actor identity to session and active PostgreSQL transaction."""
    session.info["rls_user_id"] = user_id
    session.info["rls_user_role"] = role
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        if not session.in_transaction():
            session.begin()
        session.execute(
            text(
                "SELECT set_config('app.user_id', :uid, true), "
                "set_config('app.user_role', :role, true)"
            ),
            {"uid": user_id, "role": role},
        )


def reset_postgres_rls_context(session: Session) -> None:
    """Reset PostgreSQL session GUCs and rollback dangling work before returning to pool."""
    session.info.pop("rls_user_id", None)
    session.info.pop("rls_user_role", None)
    try:
        if session.in_transaction():
            session.rollback()
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            session.execute(text("RESET app.user_id"))
            session.execute(text("RESET app.user_role"))
            if session.in_transaction():
                session.rollback()
    except Exception:
        if session.in_transaction():
            session.rollback()


@contextmanager
def system_rls_context(session: Session) -> Iterator[Session]:
    """Trusted internal context for startup seeding, background SLA monitor, and CLI scripts."""
    prev_uid = session.info.get("rls_user_id")
    prev_role = session.info.get("rls_user_role")
    apply_postgres_rls_context(session, user_id="system", role="system")
    try:
        yield session
    finally:
        reset_postgres_rls_context(session)
        if prev_uid is not None:
            session.info["rls_user_id"] = prev_uid
        if prev_role is not None:
            session.info["rls_user_role"] = prev_role


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a public/untagged database session (fail-closed RLS)."""
    factory = get_session_factory()
    session = factory()
    apply_postgres_rls_context(session, user_id="", role="")
    try:
        yield session
    finally:
        reset_postgres_rls_context(session)
        session.close()


def get_actor_db(
    actor: ActorContext = Depends(get_actor_context),
) -> Generator[Session, None, None]:
    """Transaction-scoped FastAPI DB dependency binding ActorContext to PostgreSQL RLS GUCs."""
    factory = get_session_factory()
    session = factory()
    apply_postgres_rls_context(session, user_id=actor.user_id, role=actor.role)
    try:
        yield session
    finally:
        reset_postgres_rls_context(session)
        session.close()
