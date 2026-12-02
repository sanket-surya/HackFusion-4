"""Langfuse 5.2+ OpenTelemetry tracing instrumentation with safe local trace fallback.

Traces every workflow stage starting from the first LLM intake call without
exposing private chain-of-thought or sensitive complaint bodies in public views.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from backend.app.config import Settings, get_settings

logger = logging.getLogger(__name__)
_LANGFUSE_CLIENT_CACHE: dict[tuple[str, str, str], Any] = {}


def _get_shared_langfuse_client(settings: Settings) -> Any | None:
    """Return a cached Langfuse SDK v5 client instance for the configured keys."""
    if not settings.langfuse_configured:
        return None
    cache_key = (
        settings.langfuse_public_key.strip(),
        settings.langfuse_secret_key.strip(),
        settings.langfuse_host.strip(),
    )
    if cache_key in _LANGFUSE_CLIENT_CACHE:
        return _LANGFUSE_CLIENT_CACHE[cache_key]
    from langfuse import Langfuse

    client = Langfuse(
        public_key=cache_key[0],
        secret_key=cache_key[1],
        host=cache_key[2],
    )
    _LANGFUSE_CLIENT_CACHE[cache_key] = client
    return client

ObservationType = Literal[
    "generation",
    "embedding",
    "span",
    "agent",
    "tool",
    "chain",
    "retriever",
    "evaluator",
    "guardrail",
]

REQUIRED_TRACE_STAGES = [
    "intake_generation",
    "structured_output_validation",
    "citizen_confirmation",
    "policy_gate",
    "retrieval",
    "duplicate_detection",
    "sla_prediction",
    "routing",
    "tool_authorization",
    "mock_work_order",
    "final_status",
]

SPAN_OBSERVATION_TYPES: dict[str, ObservationType] = {
    "intake_generation": "generation",
    "structured_output_validation": "guardrail",
    "post_confirmation_validation": "guardrail",
    "citizen_confirmation": "span",
    "policy_gate": "guardrail",
    "retrieval": "retriever",
    "duplicate_detection": "evaluator",
    "sla_prediction": "evaluator",
    "routing": "agent",
    "tool_authorization": "tool",
    "mock_work_order": "tool",
    "final_status": "span",
}


def _derive_otel_trace_id(seed_value: str) -> str:
    """Return a valid 32-char lowercase hex OpenTelemetry trace_id."""
    try:
        from langfuse import Langfuse

        return str(Langfuse.create_trace_id(seed=seed_value))
    except Exception:
        return hashlib.sha256(seed_value.encode("utf-8")).hexdigest()[:32]


class TraceSession:
    """Collects Langfuse v5 OTEL spans/LangGraph callbacks and persists local trace artifacts."""

    def __init__(
        self,
        *,
        grievance_id: str,
        trace_id: str | None = None,
        scenario_label: str | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.grievance_id = grievance_id
        self.otel_trace_id = (
            trace_id.removeprefix("trace-")
            if trace_id and len(trace_id.removeprefix("trace-")) == 32
            else _derive_otel_trace_id(grievance_id)
        )
        self.trace_id = trace_id or f"trace-{self.otel_trace_id}"
        self.scenario_label = scenario_label
        self.langfuse_mode = (
            "langfuse_sdk_v5_otel" if self.settings.langfuse_configured else "local_trace_fallback"
        )
        self.langfuse_url: str | None = None
        self.created_at = datetime.now(UTC).isoformat()
        self.spans: list[dict[str, Any]] = []
        self._lf_client: Any = None
        self._init_langfuse()

    def _traces_dir(self) -> Path:
        path = self.settings.resolved_local_data_dir / "traces"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _init_langfuse(self) -> None:
        if not self.settings.langfuse_configured:
            return
        try:
            self._lf_client = _get_shared_langfuse_client(self.settings)
            host = self.settings.langfuse_host.rstrip("/")
            self.langfuse_url = f"{host}/trace/{self.otel_trace_id}"
        except Exception as exc:
            logger.warning("Langfuse v5 initialization fell back locally (%s)", exc)
            self.langfuse_mode = "local_trace_fallback"
            self._lf_client = None

    def langchain_callbacks(self) -> list[Any]:
        """Return Langfuse LangChain/LangGraph CallbackHandler bound to this trace_id."""
        if self._lf_client is None:
            return []
        try:
            from langfuse.langchain import CallbackHandler

            handler = CallbackHandler(
                public_key=self.settings.langfuse_public_key,
                trace_context={"trace_id": self.otel_trace_id},
            )
            return [handler]
        except Exception as exc:
            logger.warning("Langfuse CallbackHandler skipped (%s)", exc)
            return []

    @classmethod
    def load_or_create(
        cls,
        *,
        grievance_id: str,
        trace_id: str | None = None,
        scenario_label: str | None = None,
        settings: Settings | None = None,
    ) -> TraceSession:
        """Reload an existing local trace file so resumed graphs append to the same trace."""
        session = cls(
            grievance_id=grievance_id,
            trace_id=trace_id,
            scenario_label=scenario_label,
            settings=settings,
        )
        if trace_id:
            existing = load_trace(trace_id, settings=session.settings)
            if existing is not None:
                session.spans = list(existing.get("spans", []))
                session.created_at = str(existing.get("created_at", session.created_at))
                if existing.get("scenario_label") and not session.scenario_label:
                    session.scenario_label = str(existing["scenario_label"])
        return session

    def record_span(
        self,
        span_name: str,
        *,
        latency_ms: float = 1.0,
        attributes: dict[str, Any] | None = None,
        is_generation: bool = False,
        model_name: str | None = None,
        token_usage: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Record a typed observation both in local trace JSON and Langfuse v5 OTEL SDK."""
        now = datetime.now(UTC)
        safe_attrs = dict(attributes or {})
        for forbidden in ("chain_of_thought", "reasoning", "internal_monologue"):
            safe_attrs.pop(forbidden, None)
        if model_name:
            safe_attrs["model_name"] = model_name
        if token_usage:
            safe_attrs["token_usage"] = token_usage

        obs_type: ObservationType = (
            "generation"
            if is_generation
            else SPAN_OBSERVATION_TYPES.get(span_name, "span")
        )
        safe_attrs["observation_type"] = obs_type

        span_entry = {
            "span_name": span_name,
            "started_at": now.isoformat(),
            "ended_at": now.isoformat(),
            "latency_ms": round(float(latency_ms), 2),
            "attributes": safe_attrs,
        }
        self.spans.append(span_entry)

        if self._lf_client is not None and hasattr(self._lf_client, "start_as_current_observation"):
            try:
                usage_details = (
                    {str(k): int(v) for k, v in token_usage.items()} if token_usage else None
                )
                with self._lf_client.start_as_current_observation(
                    name=span_name,
                    as_type=obs_type,
                    trace_context={"trace_id": self.otel_trace_id},
                    model=model_name if obs_type == "generation" else None,
                    usage_details=usage_details if obs_type == "generation" else None,
                    metadata=safe_attrs,
                ):
                    pass
            except Exception as exc:
                logger.warning("Langfuse OTEL observation skipped (%s)", exc)

        self.flush(remote=False)
        return span_entry

    def flush(self, *, remote: bool = True) -> None:
        """Persist trace JSON locally and optionally flush Langfuse OTel client."""
        payload = self.to_dict()
        trace_file = self._traces_dir() / f"{self.trace_id}.json"
        trace_file.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

        if remote and self._lf_client is not None and hasattr(self._lf_client, "flush"):
            try:
                self._lf_client.flush()
            except Exception as exc:
                logger.warning("Langfuse flush skipped (%s)", exc)

    def finish(self) -> None:
        """Flush both local JSON trace and remote Langfuse OTel spans once at workflow end."""
        self.flush(remote=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "grievance_id": self.grievance_id,
            "scenario_label": self.scenario_label,
            "langfuse_mode": self.langfuse_mode,
            "langfuse_url": self.langfuse_url,
            "created_at": self.created_at,
            "spans": self.spans,
        }


def load_trace(trace_id: str, settings: Settings | None = None) -> dict[str, Any] | None:
    """Load a persisted trace record by ID."""
    cfg = settings or get_settings()
    trace_file = cfg.resolved_local_data_dir / "traces" / f"{trace_id}.json"
    if not trace_file.is_file():
        return None
    return dict(json.loads(trace_file.read_text(encoding="utf-8")))


def list_traces(settings: Settings | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """List recent local trace artifacts."""
    cfg = settings or get_settings()
    traces_dir = cfg.resolved_local_data_dir / "traces"
    if not traces_dir.exists():
        return []
    files = sorted(traces_dir.glob("trace-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    items: list[dict[str, Any]] = []
    for f in files[:limit]:
        try:
            items.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception as exc:
            logger.warning("Skipping unreadable trace file %s (%s)", f.name, exc)
            continue
    return items


class SpanTimer:
    """Simple context timer for span latency measurement."""

    def __init__(self) -> None:
        self._start = time.perf_counter()

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self._start) * 1000.0
