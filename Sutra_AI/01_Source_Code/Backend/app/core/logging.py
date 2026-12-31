"""Structured application logging configuration."""

from __future__ import annotations

import logging
import os

_CONFIGURED = False


def configure_logging(level: str | None = None) -> None:
    """Configure consistent log formatting without exposing secret values."""
    global _CONFIGURED
    resolved = (level or os.getenv("LOG_LEVEL") or "INFO").upper()
    if _CONFIGURED:
        logging.getLogger().setLevel(resolved)
        return
    logging.basicConfig(
        level=resolved,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a module-scoped logger."""
    return logging.getLogger(name)
