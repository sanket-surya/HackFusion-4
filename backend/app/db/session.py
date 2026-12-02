"""Database engine, Neon/SQLite session factory, and schema initialization."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import Settings, get_settings
from backend.app.db.models import Base

_engine_cache: dict[str, Engine] = {}
_sessionmaker_cache: dict[str, sessionmaker[Session]] = {}


def _build_engine_kwargs(url: str) -> dict[str, object]:
    """Configure SQLite pragmas or Neon Serverless Postgres (-pooler) connection options."""
    kwargs: dict[str, object] = {"pool_pre_ping": True, "future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        return kwargs

    connect_args: dict[str, object] = {}
    if url.startswith("postgresql") and "sslmode=" not in url:
        connect_args["sslmode"] = "require"
    if "-pooler" in url:
        # Neon PgBouncer transaction-pooler requires disabling psycopg server prepared statements
        connect_args["prepare_threshold"] = None
    if connect_args:
        kwargs["connect_args"] = connect_args

    kwargs["pool_recycle"] = 300
    kwargs["pool_size"] = 5
    kwargs["max_overflow"] = 10
    return kwargs


def get_engine(settings: Settings | None = None) -> Engine:
    """Create or return a cached SQLAlchemy engine for the configured runtime DB URL."""
    cfg = settings or get_settings()
    url = cfg.resolved_database_url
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


def get_direct_engine(settings: Settings | None = None) -> Engine:
    """Return engine targeting direct (non-pooler) URL for DDL / Alembic migrations."""
    cfg = settings or get_settings()
    url = cfg.resolved_direct_database_url
    if url in _engine_cache:
        return _engine_cache[url]
    engine = create_engine(url, **_build_engine_kwargs(url))
    _engine_cache[url] = engine
    return engine


def get_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    """Return a cached SQLAlchemy sessionmaker."""
    cfg = settings or get_settings()
    url = cfg.resolved_database_url
    if url not in _sessionmaker_cache:
        engine = get_engine(cfg)
        _sessionmaker_cache[url] = sessionmaker(
            bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
        )
    return _sessionmaker_cache[url]


def _ensure_additive_columns(engine: Engine) -> None:
    """Safely add newly introduced columns to existing local SQLite databases."""
    inspector = inspect(engine)
    if not inspector.has_table("grievances"):
        return
    grievance_cols = {col["name"] for col in inspector.get_columns("grievances")}
    audit_cols = (
        {col["name"] for col in inspector.get_columns("audit_logs")}
        if inspector.has_table("audit_logs")
        else set()
    )
    json_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
    alter_statements: list[str] = []
    if "sentiment" not in grievance_cols:
        alter_statements.append(
            "ALTER TABLE grievances ADD COLUMN sentiment VARCHAR(32) NOT NULL DEFAULT 'CONCERNED'"
        )
    if "affected_scope" not in grievance_cols:
        alter_statements.append(
            "ALTER TABLE grievances ADD COLUMN affected_scope VARCHAR(32) "
            "NOT NULL DEFAULT 'LOCALITY'"
        )
    if "retrieved_evidence_snapshot" not in grievance_cols:
        alter_statements.append(
            f"ALTER TABLE grievances ADD COLUMN retrieved_evidence_snapshot "
            f"{json_type} NOT NULL DEFAULT '[]'"
        )
    if audit_cols and "model_name" not in audit_cols:
        alter_statements.append("ALTER TABLE audit_logs ADD COLUMN model_name VARCHAR(128)")

    if alter_statements:
        with engine.begin() as conn:
            for stmt in alter_statements:
                conn.execute(text(stmt))


def init_db(settings: Settings | None = None) -> None:
    """Create pgvector extension (on Postgres) and all tables cleanly (idempotent)."""
    cfg = settings or get_settings()
    engine = get_direct_engine(cfg) if cfg.is_postgres else get_engine(cfg)
    if cfg.is_postgres:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(bind=engine)
    _ensure_additive_columns(engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.close()
