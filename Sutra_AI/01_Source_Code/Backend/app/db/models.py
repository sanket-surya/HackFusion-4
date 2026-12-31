"""SQLAlchemy 2.0 ORM models covering all 13 core HackFusion grievance tables."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class EmbeddingVectorType(TypeDecorator[list[float]]):
    """Stores 384-dim vectors as pgvector on PostgreSQL and JSON text on SQLite."""

    impl = Text
    cache_ok = True

    class Comparator(TypeDecorator.Comparator[list[float]]):
        """Expose pgvector distance operators (`cosine_distance`, `l2_distance`)."""

        def cosine_distance(self, other: object) -> Any:
            return self.op("<=>", return_type=Float)(other)

        def l2_distance(self, other: object) -> Any:
            return self.op("<->", return_type=Float)(other)

    comparator_factory = Comparator

    def __init__(self, dim: int = 384) -> None:
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            try:
                from pgvector.sqlalchemy import Vector

                return dialect.type_descriptor(Vector(self.dim))
            except ImportError:
                return dialect.type_descriptor(Text())
        return dialect.type_descriptor(Text())

    def process_bind_param(self, value: list[float] | None, dialect: Any) -> Any:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return [float(x) for x in value]
        return json.dumps([float(x) for x in value])

    def process_result_value(self, value: Any, dialect: Any) -> list[float] | None:
        if value is None:
            return None
        if isinstance(value, list):
            return [float(x) for x in value]
        if isinstance(value, str):
            parsed = json.loads(value)
            return [float(x) for x in parsed]
        return [float(x) for x in list(value)]


class DepartmentDirectory(Base):
    """Synthetic department directory (20 rows)."""

    __tablename__ = "department_directory"

    department_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    department_name: Mapped[str] = mapped_column(String(200), nullable=False)
    service_scope: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction_type: Mapped[str] = mapped_column(String(64), nullable=False)
    jurisdiction_mapping: Mapped[str] = mapped_column(Text, nullable=False)
    contact_email_demo: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_channel: Mapped[str] = mapped_column(String(100), nullable=False)
    mock_webhook_id: Mapped[str] = mapped_column(String(64), nullable=False)
    is_real_contact: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False)


class CategoryMaster(Base):
    """Category policy source of truth (30 rows)."""

    __tablename__ = "category_master"

    category_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    category: Mapped[str] = mapped_column(String(120), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(200), nullable=False)
    responsible_department_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=False
    )
    responsible_department: Mapped[str] = mapped_column(String(200), nullable=False)
    default_assignee: Mapped[str] = mapped_column(String(200), nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    default_priority: Mapped[str] = mapped_column(String(16), nullable=False)
    auto_resolution_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    policy_note: Mapped[str] = mapped_column(Text, nullable=False)


class GrievanceHistory(Base):
    """Historical synthetic grievance records (800 rows)."""

    __tablename__ = "grievance_history"
    __table_args__ = (
        # Hot filter used by SLA overdue scan and duplicate pre-filter
        Index("ix_gh_locality_status", "broad_location_locality", "status"),
        Index("ix_gh_category_status", "category_id", "status"),
    )

    grievance_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    complaint_text: Mapped[str] = mapped_column(Text, nullable=False)
    category_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("category_master.category_id"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(120), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(200), nullable=False)
    department_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=False
    )
    broad_location_taluka: Mapped[str] = mapped_column(String(100), nullable=False)
    broad_location_locality: Mapped[str] = mapped_column(String(120), nullable=False)
    submission_date: Mapped[date] = mapped_column(Date, nullable=False)
    resolution_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    resolution_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    citizen_feedback: Mapped[str] = mapped_column(String(64), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    resolution_actor: Mapped[str] = mapped_column(String(32), nullable=False)
    ai_auto_closed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    data_origin: Mapped[str] = mapped_column(String(32), nullable=False, default="SYNTHETIC_DEMO")


class Grievance(Base):
    """Active citizen grievances submitted via the prototype."""

    __tablename__ = "grievances"
    __table_args__ = (
        # Composite indexes for the hottest query paths in list_grievances and operations
        Index("ix_grievances_status_created", "status", "created_at"),
        Index("ix_grievances_category_status", "category_id", "status"),
        Index("ix_grievances_taluka_status", "taluka", "status"),
        Index("ix_grievances_citizen", "citizen_id"),
    )

    grievance_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    citizen_id: Mapped[str] = mapped_column(String(128), nullable=False, default="demo-citizen")
    original_text: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("category_master.category_id"), nullable=True
    )
    subcategory: Mapped[str | None] = mapped_column(String(200), nullable=True)
    department_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=True
    )
    taluka: Mapped[str | None] = mapped_column(String(100), nullable=True)
    locality: Mapped[str | None] = mapped_column(String(120), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    urgency: Mapped[str] = mapped_column(String(16), nullable=False, default="MEDIUM")
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="MEDIUM")
    sentiment: Mapped[str] = mapped_column(String(32), nullable=False, default="CONCERNED")
    affected_scope: Mapped[str] = mapped_column(String(32), nullable=False, default="LOCALITY")
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence_level: Mapped[str] = mapped_column(String(16), nullable=False, default="INVALID")
    missing_information: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    auto_resolution_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    policy_decision: Mapped[str] = mapped_column(String(64), nullable=False, default="PENDING")
    policy_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    human_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    citizen_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    disputed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    department_assigned: Mapped[str | None] = mapped_column(String(200), nullable=True)
    work_order_created: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sla_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    submission_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sla_risk: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="DRAFT")
    audit_event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    retrieved_evidence_snapshot: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    trace_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    thread_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    data_origin: Mapped[str] = mapped_column(String(32), nullable=False, default="SYNTHETIC_DEMO")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class GrievanceEmbedding(Base):
    """Vector embeddings and hybrid search text for RAG and duplicate scoring."""

    __tablename__ = "grievance_embeddings"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    grievance_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    category_id: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    taluka: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    locality: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    submission_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    redacted_summary: Mapped[str] = mapped_column(Text, nullable=False)
    search_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(EmbeddingVectorType(384), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )




class GrievanceDuplicate(Base):
    """Non-destructive duplicate / related-case relationships and alerts."""

    __tablename__ = "grievance_duplicates"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    new_grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    related_grievance_id: Mapped[str] = mapped_column(String(32), nullable=False)
    related_source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    duplicate_score: Mapped[float] = mapped_column(Float, nullable=False)
    text_similarity: Mapped[float] = mapped_column(Float, nullable=False)
    location_similarity: Mapped[float] = mapped_column(Float, nullable=False)
    time_proximity: Mapped[float] = mapped_column(Float, nullable=False)
    alert_level: Mapped[str] = mapped_column(String(32), nullable=False)
    review_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="PENDING_REVIEW"
    )
    note: Mapped[str] = mapped_column(
        Text, nullable=False, default="Preserved both grievance IDs; no silent merge."
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )




class SlaPrediction(Base):
    """Category-master SLA due date and risk prediction (recommendation only)."""

    __tablename__ = "sla_predictions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    category_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    submission_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    due_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    remaining_days: Mapped[float] = mapped_column(Float, nullable=False)
    sla_risk: Mapped[str] = mapped_column(String(16), nullable=False)
    is_recommendation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    disclaimer: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=(
            "Demo SLA recommendation from category_master; "
            "not verified government performance."
        ),
    )
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class ReviewQueueItem(Base):
    """Officer human-review queue."""

    __tablename__ = "review_queue"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, unique=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence_level: Mapped[str] = mapped_column(String(16), nullable=False)
    assigned_officer_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    review_status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    decision_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )




class WorkOrder(Base):
    """Controlled simulated work orders (never triggers external email/webhook)."""

    __tablename__ = "work_orders"

    work_order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    department_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=False
    )
    assignee: Mapped[str] = mapped_column(String(200), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="SIMULATED_CREATED")
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )




class AuditLog(Base):
    """Structured audit trail (concise output summaries only; zero chain-of-thought)."""

    __tablename__ = "audit_logs"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_name: Mapped[str] = mapped_column(String(128), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    output_summary: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    policy_result: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class GraphCheckpoint(Base):
    """Persisted LangGraph pause/resume state checkpoints."""

    __tablename__ = "graph_checkpoints"
    __table_args__ = (
        UniqueConstraint("thread_id", "checkpoint_ns", "checkpoint_id", name="uq_graph_ckpt"),
    )

    thread_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(64), primary_key=True, default="")
    checkpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    pending_interrupt: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class Attachment(Base):
    """Metadata for grievance attachments (flagged for redaction when sensitive)."""

    __tablename__ = "attachments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    storage_ref: Mapped[str] = mapped_column(Text, nullable=False)
    redacted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sha256_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    perceptual_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence_role: Mapped[str] = mapped_column(String(32), nullable=False, default="citizen")
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    gps_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    gps_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exif_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )




class SimulatedNotification(Base):
    """Simulated department webhook / notification log (never dispatched externally)."""

    __tablename__ = "simulated_notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    department_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=True
    )
    channel: Mapped[str] = mapped_column(String(64), nullable=False)
    target_placeholder: Mapped[str] = mapped_column(String(200), nullable=False)
    mock_webhook_id: Mapped[str] = mapped_column(String(64), nullable=False)
    message_summary: Mapped[str] = mapped_column(Text, nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    dispatched_externally: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class UserAccount(Base):
    """Registered citizen, officer, or administrator account."""

    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="citizen", index=True)
    department_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class RevokedToken(Base):
    """Revoked JWT token identifiers (JTIs) invalidated via logout."""

    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class DepartmentCapability(Base):
    """Database-driven mapping between departments and categories they may handle."""

    __tablename__ = "department_capabilities"
    __table_args__ = (
        UniqueConstraint("department_id", "category_id", name="uq_dept_cat_capability"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    department_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=False, index=True
    )
    category_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("category_master.category_id"), nullable=False, index=True
    )
    role_type: Mapped[str] = mapped_column(String(16), nullable=False, default="SUPPORTING")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class GrievanceAssignment(Base):
    """Full primary & supporting department assignment history per grievance."""

    __tablename__ = "grievance_assignments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    department_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=False, index=True
    )
    assignment_role: Mapped[str] = mapped_column(String(16), nullable=False, default="PRIMARY")
    assigned_by: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class EmailNotification(Base):
    """Event-driven email delivery log with idempotency, retries, and redacted errors."""

    __tablename__ = "email_notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(
        String(160), nullable=False, unique=True, index=True
    )
    recipient_email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    recipient_user_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    recipient_role: Mapped[str] = mapped_column(String(32), nullable=False, default="citizen")
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    grievance_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="disabled")
    delivery_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="PENDING", index=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    last_attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NotificationPreference(Base):
    """Per-user email notification preferences and preferred language."""

    __tablename__ = "notification_preferences"

    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.user_id"), primary_key=True
    )
    email_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status_updates: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sla_and_escalations: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class PolicySnapshot(Base):
    """Ext 01: Versioned live policy snapshots (V1-V4) supporting zero-restart rollback."""

    __tablename__ = "policy_snapshots"

    version: Mapped[str] = mapped_column(String(16), primary_key=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rules_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    activated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class SecurityEvent(Base):
    """Ext 02: Persistent audit of prompt-injection and unauthorized tool attempts."""

    __tablename__ = "security_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="HIGH")
    actor_user_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    grievance_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    triggers_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    action_taken: Mapped[str] = mapped_column(String(64), nullable=False, default="BLOCKED")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class GrievanceTask(Base):
    """Ext 03: Multi-department workflow task node inside a grievance DAG."""

    __tablename__ = "grievance_tasks"

    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    department_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("department_directory.department_id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="READY")
    assigned_to: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class TaskDependency(Base):
    """Ext 03: Directed edge (task_id depends on depends_on_task_id) checked for cycles."""

    __tablename__ = "task_dependencies"
    __table_args__ = (
        UniqueConstraint("task_id", "depends_on_task_id", name="uq_task_dependency_edge"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("grievance_tasks.task_id"), nullable=False
    )
    depends_on_task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("grievance_tasks.task_id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class EvidenceVerification(Base):
    """Ext 04: Before/after repair photo anti-spoofing verification record."""

    __tablename__ = "evidence_verifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    before_attachment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    after_attachment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sha256_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    perceptual_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    gps_distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    exif_warning: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    flags_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False, default="NEEDS_HUMAN_REVIEW")
    reviewed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class OfflineSyncReceipt(Base):
    """Ext 05: Idempotency receipts preventing duplicate offline-synced grievances."""

    __tablename__ = "offline_sync_receipts"

    client_request_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    citizen_id: Mapped[str] = mapped_column(String(128), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class CitizenFollowup(Base):
    """Ext 05: Silent-citizen clarification tracking, reminders, and safe escalation."""

    __tablename__ = "citizen_followups"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    citizen_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="AWAITING_RESPONSE")
    reminder_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    timeout_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    response_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class EscalationTier(Base):
    """Ext 07: Multi-tier dispute reopening and escalation audit history."""

    __tablename__ = "escalation_tiers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    tier_level: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tier_label: Mapped[str] = mapped_column(String(64), nullable=False)
    escalated_from_role: Mapped[str] = mapped_column(String(32), nullable=False)
    escalated_to_role: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    previous_status: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    triggered_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
