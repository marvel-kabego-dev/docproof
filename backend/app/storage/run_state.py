"""Process-local pointers for the most recently created run.

Only small process-local pointers and the legacy verification context live
here. Run records, contracts, fixes, and results remain in ``history_db`` so
there is a single durable source of truth.
"""
from __future__ import annotations

import threading

from app.core.models import VerificationContext

_lock = threading.Lock()
_latest_run_id: str | None = None
_verification_contexts: dict[str, VerificationContext] = {}


def set_latest_run_id(run_id: str) -> None:
    global _latest_run_id
    with _lock:
        _latest_run_id = run_id


def get_latest_run_id() -> str | None:
    with _lock:
        return _latest_run_id


def set_verification_context(
    run_id: str,
    context: VerificationContext,
) -> None:
    with _lock:
        _verification_contexts[run_id] = context.model_copy(deep=True)


def get_verification_context(
    run_id: str,
) -> VerificationContext | None:
    with _lock:
        context = _verification_contexts.get(run_id)

    return context.model_copy(deep=True) if context is not None else None


def clear() -> None:
    """Clear every process-local pointer. Used at startup and by tests."""

    global _latest_run_id
    with _lock:
        _latest_run_id = None
        _verification_contexts.clear()
