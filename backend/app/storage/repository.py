"""Compatibility facade over the latest run in ``history_db``.

The live API uses the run-scoped routes. These helpers remain for the
transitional global routes and tests: each call resolves the latest run once
and operates only on that run's stored rows.
"""
from __future__ import annotations

from typing import List, Optional

from app.core.models import (
    DocumentationContract,
    FixSuggestion,
    RunRecord,
    VerificationContext,
)
from app.fixes.approval_flow import compute_target_file_hash
from app.storage import history_db, run_state


def latest_run_record() -> Optional[RunRecord]:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return None
    return history_db.get_run_record(run_id)


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------

def get_all_contracts() -> List[DocumentationContract]:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return []
    return history_db.get_contracts(run_id)


def get_contract(
    contract_id: str,
) -> Optional[DocumentationContract]:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return None
    return history_db.get_contract(run_id, contract_id)


def replace_contracts(
    contracts: List[DocumentationContract],
) -> None:
    """Replace the latest run's stored contracts (compatibility helper)."""

    run_id = run_state.get_latest_run_id()
    if run_id is not None:
        history_db.save_contracts(run_id, contracts)


def approve_contract(
    contract_id: str,
) -> Optional[DocumentationContract]:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return None
    if not history_db.set_contract_approval(run_id, contract_id, "approved"):
        return None
    return history_db.get_contract(run_id, contract_id)


def reject_contract(
    contract_id: str,
) -> Optional[DocumentationContract]:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return None
    if not history_db.set_contract_approval(run_id, contract_id, "rejected"):
        return None
    return history_db.get_contract(run_id, contract_id)


# ---------------------------------------------------------------------------
# Fix suggestions
# ---------------------------------------------------------------------------

def replace_fixes(
    fixes: List[FixSuggestion],
) -> None:
    """Replace the latest run's stored fixes (compatibility helper).

    When the latest run has a verification context, target file hashes are
    captured the same way production verification captures them.
    """

    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return

    context = run_state.get_verification_context(run_id)
    prepared: list[FixSuggestion] = []

    for fix in fixes:
        if fix.target_file_hash is None and context is not None:
            target_hash = compute_target_file_hash(
                context.repository_path,
                fix.target_file,
            )
            if target_hash is not None:
                fix = fix.model_copy(
                    update={"target_file_hash": target_hash}
                )
        prepared.append(fix)

    history_db.save_fixes(run_id, prepared)


def get_all_fixes() -> List[FixSuggestion]:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return []
    return history_db.get_fixes(run_id)


def get_fix(
    contract_id: str,
) -> Optional[FixSuggestion]:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return None
    return history_db.get_fix(run_id, contract_id)


# ---------------------------------------------------------------------------
# Verification context
# ---------------------------------------------------------------------------

def set_verification_context(
    repository_path: str,
    backend_path: Optional[str] = None,
    documentation: Optional[List[str]] = None,
) -> VerificationContext:
    """Remember repository information for the latest run."""

    context = VerificationContext(
        repository_path=repository_path,
        backend_path=backend_path,
        documentation=documentation or [],
    )

    run_id = run_state.get_latest_run_id()
    if run_id is not None:
        run_state.set_verification_context(run_id, context)

    return context


def get_verification_context() -> Optional[VerificationContext]:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        return None
    return run_state.get_verification_context(run_id)
