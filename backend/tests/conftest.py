from __future__ import annotations

import pytest

from app.api import verify as verify_api
from app.runs import execution
from app.storage import run_state


@pytest.fixture(autouse=True)
def isolate_history_database(
    tmp_path,
    monkeypatch,
):
    """Keep test history databases outside the real DocProof database."""

    database_path = (
        tmp_path
        / "docproof-test-history.db"
    )

    monkeypatch.setenv(
        "DOCPROOF_HISTORY_DB",
        str(database_path),
    )

    yield


@pytest.fixture(autouse=True)
def use_synchronous_run_executor():
    """Run verification inline instead of relying on pytest detection."""

    previous = execution.get_executor()
    execution.set_executor(execution.SynchronousExecutor())
    run_state.clear()
    verify_api.reset_state()

    yield

    execution.set_executor(previous)
    run_state.clear()
    verify_api.reset_state()
