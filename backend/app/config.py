"""Application configuration loaded from environment variables with safe local fallbacks."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def normalize_postgres_url(raw: str) -> str:
    """Normalize postgresql:// or postgres:// URLs to SQLAlchemy psycopg v3 driver."""
    clean = raw.strip()
    if clean.startswith("postgresql://"):
        return "postgresql+psycopg://" + clean[len("postgresql://") :]
    if clean.startswith("postgres://"):
        return "postgresql+psycopg://" + clean[len("postgres://") :]
    return clean


class Settings(BaseSettings):
    """Runtime settings for API, DB, Auth, LLM, Redis, and Langfuse."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    app_name: str = "HackFusion 4.0 — Agentic AI for Grievance Redressal (Prototype)"
    demo_mode: bool = True
    local_data_dir: str = "backend/local_data"

    api_host: str = "0.0.0.0"  # noqa: S104
    api_port: int = 8000
    cors_origins: str = (
        "http://localhost:3000,http://127.0.0.1:3000,"
        "http://localhost:5173,http://127.0.0.1:5173"
    )

    database_url: str = ""
    database_url_unpooled: str = ""
    db_fallback_to_sqlite: bool = True

    # Generic JWT / JWKS authentication (OIDC / JWKS / HMAC secrets)
    jwt_secret: str = ""
    jwt_jwks_url: str = ""
    jwt_issuer: str = ""
    jwt_audience: str = ""
    access_token_expire_minutes: int = Field(default=60, ge=5, le=1440)

    llm_provider: str = "auto"
    qwen_api_key: str = ""
    qwen_base_url: str = "https://api.groq.com/openai/v1"
    qwen_model: str = "qwen/qwen3.8-27b"
    google_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    voice_stt_provider: str = "auto"
    sarvam_api_key: str = ""
    sarvam_stt_model: str = "saaras:v4"
    sarvam_api_url: str = "https://api.sarvam.ai/speech-to-text"

    redis_url: str = ""

    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_enabled: bool = True

    demo_auth_enabled: bool = True

    intake_rate_limit_enabled: bool = True
    intake_rate_limit_per_minute: int = Field(default=60, ge=1, le=10000)

    sensitive_classifier_enabled: bool = True
    sensitive_classifier_threshold: float | None = Field(default=None, ge=0.05, le=0.95)
    sensitive_classifier_path: str = "backend/app/ml/artifacts/sensitive_classifier.joblib"

    # Email notifications (SMTP / Resend API / console / disabled)
    email_provider: str = "disabled"
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    resend_api_key: str = ""
    email_from: str = "noreply@sutra-ai.local"
    email_from_name: str = "Sutra AI Grievance Service"
    email_max_retries: int = Field(default=3, ge=1, le=10)
    email_rate_limit_per_minute: int = Field(default=30, ge=1, le=1000)

    # WhatsApp notifications & inbound webhook (Twilio Sandbox / console / disabled)
    whatsapp_provider: str = "disabled"
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_whatsapp_from: str = "whatsapp:+14155238886"
    twilio_content_sid: str = ""
    whatsapp_default_recipient: str = ""
    whatsapp_verify_signature: bool = True

    @property
    def active_email_mode(self) -> str:
        provider = self.email_provider.strip().lower()
        if provider == "smtp" and self.smtp_host.strip():
            return "smtp"
        if provider == "resend" and self.resend_api_key.strip():
            return "resend"
        if provider == "console":
            return "console"
        return "disabled"

    @property
    def active_whatsapp_mode(self) -> str:
        provider = self.whatsapp_provider.strip().lower()
        if (
            provider == "twilio"
            and self.twilio_account_sid.strip()
            and self.twilio_auth_token.strip()
            and self.twilio_whatsapp_from.strip()
        ):
            return "twilio"
        if provider == "console":
            return "console"
        return "disabled"

    @field_validator("sensitive_classifier_threshold", mode="before")
    @classmethod
    def _empty_threshold_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    embedding_dim: int = Field(default=384, ge=64, le=1536)

    @property
    def resolved_local_data_dir(self) -> Path:
        path = Path(self.local_data_dir)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def fallback_sqlite_url(self) -> str:
        db_file = self.resolved_local_data_dir / "grievance_demo.db"
        return f"sqlite:///{db_file.as_posix()}"

    @property
    def resolved_database_url(self) -> str:
        raw = self.database_url.strip()
        if raw:
            return normalize_postgres_url(raw)
        return self.fallback_sqlite_url

    @property
    def resolved_migration_database_url(self) -> str:
        """Prefer unpooled direct PostgreSQL URL for DDL/Alembic when paired with pooled host."""
        primary = self.resolved_database_url
        if not primary.startswith("postgresql"):
            return primary
        raw_unpooled = self.database_url_unpooled.strip()
        if not raw_unpooled:
            return primary
        unpooled = normalize_postgres_url(raw_unpooled)
        p_host = (urlparse(primary).hostname or "").lower()
        u_host = (urlparse(unpooled).hostname or "").lower()
        if p_host and u_host and p_host.replace("-pooler.", ".") == u_host:
            return unpooled
        return primary

    @property
    def resolved_jwt_secret(self) -> str:
        """Return configured JWT HMAC secret."""
        return self.jwt_secret.strip()

    @property
    def is_postgres(self) -> bool:
        return self.resolved_database_url.startswith("postgresql")

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def langfuse_configured(self) -> bool:
        return bool(
            self.langfuse_enabled
            and self.langfuse_public_key.strip()
            and self.langfuse_secret_key.strip()
        )

    @property
    def active_llm_mode(self) -> str:
        provider = self.llm_provider.strip().lower()
        if provider == "mock":
            return "mock_local_structured"
        if provider == "qwen" and self.qwen_api_key.strip():
            return "qwen"
        if provider == "gemini" and self.google_api_key.strip():
            return "gemini"
        if provider == "auto":
            if self.qwen_api_key.strip():
                return "qwen"
            if self.google_api_key.strip():
                return "gemini"
        return "mock_local_structured"

    @property
    def active_voice_mode(self) -> str:
        provider = self.voice_stt_provider.strip().lower()
        if provider == "mock":
            return "mock_voice_transcriber"
        if provider in {"auto", "sarvam"} and self.sarvam_api_key.strip():
            return "sarvam_stt"
        if provider in {"auto", "gemini"} and self.google_api_key.strip():
            return "gemini_audio"
        return "mock_voice_transcriber"


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
