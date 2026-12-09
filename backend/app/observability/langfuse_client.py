"""Langfuse 5.2+ OpenTelemetry tracing instrumentation with safe local trace fallback.

Traces every workflow stage starting from the first LLM intake call without
exposing private chain-of-thought or sensitive complaint bodies in public views.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from backend.app.config import Settings, get_settings

logger = logging.getLogger(__name__)
_LANGFUSE_CLIENT_CACHE: dict[tuple[str, str, str], Any] = {}
_ACTIVE_OTEL_TRACE_ID: ContextVar[str | None] = ContextVar(
    "hackfusion_active_otel_trace_id", default=None
)
_FORBIDDEN_TRACE_KEYS = frozenset(
    {
        "chain_of_thought",
        "reasoning",
        "internal_monologue",
        "audio_base64",
        "transcript_override",
        "citizen_id",
    }
)
_FORBIDDEN_ATTR_KEYS = _FORBIDDEN_TRACE_KEYS | frozenset({"original_text", "description"})


def _sanitize_trace_payload(value: Any, *, depth: int = 0) -> Any:
    """Recursively strip forbidden reasoning/secret/PII keys from trace IO payloads."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= 2000 else f"{value[:1997]}..."
    if depth >= 5:
        return str(value)[:500]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.lower() in _FORBIDDEN_TRACE_KEYS:
                continue
            cleaned[key_str] = _sanitize_trace_payload(v, depth=depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize_trace_payload(item, depth=depth + 1) for item in list(value)[:25]]
    return str(value)[:500]


class _StageSpanHandle:
    """Mutable handle allowing a parent stage span to record safe redacted I/O before closing."""

    def __init__(self, obs: Any | None = None) -> None:
        self._obs = obs
        self.input_data: Any = None
        self.output_data: Any = None

    def set_input(self, data: Any) -> None:
        self.input_data = _sanitize_trace_payload(data)

    def set_output(self, data: Any) -> None:
        self.output_data = _sanitize_trace_payload(data)


class _StepSpanHandle:
    """Mutable handle capturing real step timing and sanitized input/output for a node span."""

    def __init__(
        self,
        *,
        session: TraceSession,
        span_name: str,
        obs_type: ObservationType,
        started_at: datetime,
        start_perf: float,
        obs: Any | None = None,
        initial_input: Any = None,
        initial_attrs: dict[str, Any] | None = None,
    ) -> None:
        self._session = session
        self.span_name = span_name
        self.obs_type = obs_type
        self.started_at = started_at
        self._start_perf = start_perf
        self._obs = obs
        self._input_data = _sanitize_trace_payload(initial_input)
        self._output_data: Any = None
        self._attrs: dict[str, Any] = dict(initial_attrs or {})
        self._model_name: str | None = None
        self._token_usage: dict[str, int] | None = None
        self._completed = False

    def set_result(
        self,
        *,
        input_data: Any = None,
        output_data: Any = None,
        attributes: dict[str, Any] | None = None,
        model_name: str | None = None,
        token_usage: dict[str, int] | None = None,
    ) -> None:
        """Attach sanitized input/output, model telemetry, and attributes before span exit."""
        if input_data is not None:
            self._input_data = _sanitize_trace_payload(input_data)
        if output_data is not None:
            self._output_data = _sanitize_trace_payload(output_data)
        if attributes:
            self._attrs.update(attributes)
        if model_name is not None:
            self._model_name = model_name
        if token_usage is not None:
            self._token_usage = token_usage

    def _finalize(self) -> dict[str, Any]:
        if self._completed:
            return {}
        self._completed = True
        latency_ms = max(0.05, (time.perf_counter() - self._start_perf) * 1000.0)
        ended_at = max(
            datetime.now(UTC),
            self.started_at + timedelta(milliseconds=latency_ms),
        )
        safe_attrs = self._session._prepare_attributes(
            self._attrs,
            obs_type=self.obs_type,
            model_name=self._model_name,
            token_usage=self._token_usage,
        )
        if self._obs is not None:
            try:
                usage_details = (
                    {str(k): int(v) for k, v in self._token_usage.items()}
                    if self._token_usage and self.obs_type == "generation"
                    else None
                )
                self._obs.update(
                    input=self._input_data,
                    output=self._output_data,
                    model=self._model_name if self.obs_type == "generation" else None,
                    usage_details=usage_details,
                    metadata=safe_attrs,
                )
            except Exception as exc:
                logger.warning("Langfuse OTEL step update skipped (%s)", exc)

        return self._session._append_and_persist_span(
            span_name=self.span_name,
            started_at=self.started_at,
            ended_at=ended_at,
            latency_ms=latency_ms,
            input_data=self._input_data,
            output_data=self._output_data,
            attributes=safe_attrs,
        )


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
    """Collects Langfuse v5 OTEL spans and persists sanitized local trace artifacts."""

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

    def _prepare_attributes(
        self,
        attributes: dict[str, Any] | None,
        *,
        obs_type: ObservationType,
        model_name: str | None = None,
        token_usage: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        safe_attrs = dict(attributes or {})
        for forbidden in _FORBIDDEN_ATTR_KEYS:
            safe_attrs.pop(forbidden, None)
        if model_name:
            safe_attrs["model_name"] = model_name
        if token_usage:
            safe_attrs["token_usage"] = token_usage
        safe_attrs["observation_type"] = obs_type
        return safe_attrs

    def _append_and_persist_span(
        self,
        *,
        span_name: str,
        started_at: datetime,
        ended_at: datetime,
        latency_ms: float,
        input_data: Any,
        output_data: Any,
        attributes: dict[str, Any],
    ) -> dict[str, Any]:
        latest = load_trace(self.trace_id, settings=self.settings)
        if latest is not None and len(latest.get("spans", [])) > len(self.spans):
            self.spans = list(latest.get("spans", []))
        span_entry: dict[str, Any] = {
            "span_name": span_name,
            "started_at": started_at.isoformat(),
            "ended_at": ended_at.isoformat(),
            "latency_ms": round(float(latency_ms), 2),
            "input": input_data,
            "output": output_data,
            "attributes": attributes,
        }
        self.spans.append(span_entry)
        self.flush(remote=False)
        return span_entry

    @contextmanager
    def stage_span(
        self,
        stage_name: str,
        *,
        as_type: ObservationType = "agent",
        session_id: str | None = None,
        trace_name: str | None = None,
        input_data: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[_StageSpanHandle]:
        """Wrap a LangGraph run in a parent Langfuse agent span with session context."""
        handle = _StageSpanHandle()
        if input_data is not None:
            handle.set_input(input_data)
        if (
            self._lf_client is None
            or not hasattr(self._lf_client, "start_as_current_observation")
        ):
            yield handle
            return

        safe_meta = _sanitize_trace_payload(
            {"grievance_id": self.grievance_id, "thread_id": session_id, **(metadata or {})}
        )
        token = _ACTIVE_OTEL_TRACE_ID.set(self.otel_trace_id)
        stack: ExitStack | None = None
        obs: Any | None = None
        try:
            from langfuse import propagate_attributes

            stack = ExitStack()
            obs = stack.enter_context(
                self._lf_client.start_as_current_observation(
                    name=stage_name,
                    as_type=as_type,
                    trace_context={"trace_id": self.otel_trace_id},
                    input=handle.input_data,
                    metadata=safe_meta,
                )
            )
            handle._obs = obs
            stack.enter_context(
                propagate_attributes(
                    session_id=session_id,
                    trace_name=trace_name or f"Grievance {self.grievance_id}",
                    tags=["hackfusion", "langgraph"],
                )
            )
        except Exception as exc:
            logger.warning("Langfuse OTEL stage wrapper skipped (%s)", exc)
            if stack is not None:
                try:
                    stack.close()
                except Exception as close_exc:
                    logger.debug("Langfuse OTEL stage cleanup skipped (%s)", close_exc)
                stack = None
            obs = None

        try:
            yield handle
        finally:
            if obs is not None:
                try:
                    obs.update(input=handle.input_data, output=handle.output_data)
                except Exception as exc:
                    logger.warning("Langfuse OTEL stage update skipped (%s)", exc)
            if stack is not None:
                try:
                    stack.close()
                except Exception as exc:
                    logger.warning("Langfuse OTEL stage close skipped (%s)", exc)
            _ACTIVE_OTEL_TRACE_ID.reset(token)

    @contextmanager
    def observe_step(
        self,
        span_name: str,
        *,
        as_type: ObservationType | None = None,
        input_data: Any = None,
        attributes: dict[str, Any] | None = None,
    ) -> Iterator[_StepSpanHandle]:
        """Measure a graph node with real start/end timestamps, nested parent linking, and I/O."""
        obs_type: ObservationType = as_type or SPAN_OBSERVATION_TYPES.get(span_name, "span")
        started_at = datetime.now(UTC)
        start_perf = time.perf_counter()

        stack: ExitStack | None = None
        obs: Any | None = None
        token = None
        if (
            self._lf_client is not None
            and hasattr(self._lf_client, "start_as_current_observation")
        ):
            same_active_trace = _ACTIVE_OTEL_TRACE_ID.get() == self.otel_trace_id
            trace_ctx = None if same_active_trace else {"trace_id": self.otel_trace_id}
            token = None if same_active_trace else _ACTIVE_OTEL_TRACE_ID.set(self.otel_trace_id)
            try:
                stack = ExitStack()
                obs = stack.enter_context(
                    self._lf_client.start_as_current_observation(
                        name=span_name,
                        as_type=obs_type,
                        trace_context=trace_ctx,
                        input=_sanitize_trace_payload(input_data),
                    )
                )
            except Exception as exc:
                logger.warning("Langfuse OTEL observation skipped (%s)", exc)
                if stack is not None:
                    try:
                        stack.close()
                    except Exception as close_exc:
                        logger.debug("Langfuse OTEL step cleanup skipped (%s)", close_exc)
                    stack = None
                obs = None

        handle = _StepSpanHandle(
            session=self,
            span_name=span_name,
            obs_type=obs_type,
            started_at=started_at,
            start_perf=start_perf,
            obs=obs,
            initial_input=input_data,
            initial_attrs=attributes,
        )
        try:
            yield handle
        finally:
            try:
                handle._finalize()
            finally:
                if stack is not None:
                    try:
                        stack.close()
                    except Exception as exc:
                        logger.warning("Langfuse OTEL observation close skipped (%s)", exc)
                if token is not None:
                    _ACTIVE_OTEL_TRACE_ID.reset(token)

    def record_span(
        self,
        span_name: str,
        *,
        latency_ms: float = 1.0,
        attributes: dict[str, Any] | None = None,
        input_data: Any = None,
        output_data: Any = None,
        is_generation: bool = False,
        model_name: str | None = None,
        token_usage: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Record a typed observation both in local trace JSON and Langfuse v5 OTEL SDK."""
        ended_at = datetime.now(UTC)
        started_at = ended_at - timedelta(milliseconds=max(float(latency_ms), 0.1))
        obs_type: ObservationType = (
            "generation"
            if is_generation
            else SPAN_OBSERVATION_TYPES.get(span_name, "span")
        )
        safe_attrs = self._prepare_attributes(
            attributes,
            obs_type=obs_type,
            model_name=model_name,
            token_usage=token_usage,
        )
        safe_input = _sanitize_trace_payload(input_data)
        safe_output = _sanitize_trace_payload(output_data)

        if self._lf_client is not None and hasattr(self._lf_client, "start_as_current_observation"):
            try:
                usage_details = (
                    {str(k): int(v) for k, v in token_usage.items()} if token_usage else None
                )
                same_active_trace = _ACTIVE_OTEL_TRACE_ID.get() == self.otel_trace_id
                with self._lf_client.start_as_current_observation(
                    name=span_name,
                    as_type=obs_type,
                    trace_context=None if same_active_trace else {"trace_id": self.otel_trace_id},
                    input=safe_input,
                    output=safe_output,
                    model=model_name if obs_type == "generation" else None,
                    usage_details=usage_details if obs_type == "generation" else None,
                    metadata=safe_attrs,
                ):
                    pass
            except Exception as exc:
                logger.warning("Langfuse OTEL observation skipped (%s)", exc)

        return self._append_and_persist_span(
            span_name=span_name,
            started_at=started_at,
            ended_at=ended_at,
            latency_ms=latency_ms,
            input_data=safe_input,
            output_data=safe_output,
            attributes=safe_attrs,
        )

    def flush(self, *, remote: bool = True) -> None:
        """Persist trace JSON locally and optionally flush Langfuse OTel client."""
        latest = load_trace(self.trace_id, settings=self.settings)
        if latest is not None and len(latest.get("spans", [])) > len(self.spans):
            self.spans = list(latest.get("spans", []))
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
