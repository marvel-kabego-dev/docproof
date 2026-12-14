"""Helpers for the transitional global routes.

Every legacy request resolves the latest run exactly once, then reads or
writes through the same run-scoped storage used by the canonical routes.
"""
from __future__ import annotations

from fastapi import HTTPException

from app.storage import history_db, run_state


def latest_run_id_or_404() -> str:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        raise HTTPException(
            status_code=404,
            detail="No verification run exists in this process.",
        )

    if history_db.get_run_record(run_id) is None:
        raise HTTPException(
            status_code=404,
            detail="No verification run exists in this process.",
        )

    return run_id
