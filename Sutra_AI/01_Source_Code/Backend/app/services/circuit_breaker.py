"""LLM circuit breaker — CLOSED → OPEN → HALF_OPEN state machine.

Wraps any callable (e.g. run_structured_intake). After 3 consecutive failures the
circuit OPENS and all calls immediately return the fallback value instead of hitting
the LLM provider. After a 60-second cooldown a single probe is allowed (HALF_OPEN);
on success the circuit resets to CLOSED.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

_STATE_CLOSED = "CLOSED"
_STATE_OPEN = "OPEN"
_STATE_HALF_OPEN = "HALF_OPEN"

F = TypeVar("F")


_SECRET_PATTERN = re.compile(
    r"(?:gsk_[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+)"
)


class CircuitBreaker:
    """Thread-safe circuit breaker for LLM provider calls."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        recovery_timeout_s: float = 60.0,
        name: str = "llm",
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s

        self._lock = threading.Lock()
        self._state = _STATE_CLOSED
        self._failure_count = 0
        self._opened_at: float | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def state(self) -> str:
        """Return current circuit state string."""
        with self._lock:
            return self._get_effective_state()

    @property
    def failure_count(self) -> int:
        with self._lock:
            return self._failure_count

    def call(
        self,
        fn: Callable[..., F],
        *args: Any,
        fallback: Callable[..., F] | None = None,
        fallback_args: tuple[Any, ...] = (),
        fallback_kwargs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> F:
        """Call *fn* if circuit allows; otherwise call *fallback* (or raise)."""
        with self._lock:
            effective = self._get_effective_state()

            if effective == _STATE_OPEN:
                logger.warning(
                    "CircuitBreaker[%s] OPEN — returning fallback immediately.", self.name
                )
                if fallback is not None:
                    return fallback(*(fallback_args or args), **(fallback_kwargs or kwargs))
                raise RuntimeError(
                    f"CircuitBreaker[{self.name}] is OPEN; LLM provider unavailable."
                )

            if effective == _STATE_HALF_OPEN:
                self._state = _STATE_HALF_OPEN  # probe in progress

        try:
            result = fn(*args, **kwargs)
            with self._lock:
                self._on_success()
            return result
        except Exception as exc:
            with self._lock:
                self._on_failure(exc)
            if fallback is not None:
                return fallback(*(fallback_args or args), **(fallback_kwargs or kwargs))
            raise

    def reset(self) -> None:
        """Manually reset circuit to CLOSED (useful in tests)."""
        with self._lock:
            self._state = _STATE_CLOSED
            self._failure_count = 0
            self._opened_at = None

    # ------------------------------------------------------------------
    # Internal helpers (must be called under self._lock)
    # ------------------------------------------------------------------

    def _get_effective_state(self) -> str:
        if self._state == _STATE_OPEN:
            if self._opened_at and (time.monotonic() - self._opened_at) >= self.recovery_timeout_s:
                self._state = _STATE_HALF_OPEN
                logger.info("CircuitBreaker[%s] → HALF_OPEN (probe allowed).", self.name)
        return self._state

    def _on_success(self) -> None:
        if self._state in (_STATE_HALF_OPEN, _STATE_OPEN):
            logger.info("CircuitBreaker[%s] probe succeeded → CLOSED.", self.name)
        self._state = _STATE_CLOSED
        self._failure_count = 0
        self._opened_at = None

    def _on_failure(self, exc: Exception) -> None:
        self._failure_count += 1
        safe_exc = _SECRET_PATTERN.sub("[REDACTED_SECRET]", str(exc))
        logger.warning(
            "CircuitBreaker[%s] failure %d/%d: %s",
            self.name,
            self._failure_count,
            self.failure_threshold,
            safe_exc,
        )
        if self._failure_count >= self.failure_threshold:
            if self._state != _STATE_OPEN:
                logger.error(
                    "CircuitBreaker[%s] threshold reached → OPEN (fallback active).", self.name
                )
            self._state = _STATE_OPEN
            self._opened_at = self._opened_at or time.monotonic()


# ---------------------------------------------------------------------------
# Process-wide breaker registry (per-provider + default singleton)
# ---------------------------------------------------------------------------

_REGISTRY_LOCK = threading.Lock()
_LLM_BREAKER = CircuitBreaker(failure_threshold=3, recovery_timeout_s=60.0, name="llm")
_BREAKERS: dict[str, CircuitBreaker] = {"llm": _LLM_BREAKER}


def get_circuit_breaker(name: str = "llm") -> CircuitBreaker:
    """Return a named circuit breaker singleton (default: process-wide 'llm')."""
    key = name.strip().lower() or "llm"
    with _REGISTRY_LOCK:
        if key not in _BREAKERS:
            _BREAKERS[key] = CircuitBreaker(
                failure_threshold=3, recovery_timeout_s=60.0, name=key
            )
        return _BREAKERS[key]


def get_all_breaker_states() -> dict[str, dict[str, object]]:
    """Return current state and failure count for every registered circuit breaker."""
    with _REGISTRY_LOCK:
        breakers = list(_BREAKERS.items())
    return {
        name: {"state": br.state, "failure_count": br.failure_count}
        for name, br in breakers
    }
