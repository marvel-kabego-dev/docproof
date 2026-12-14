"""Canonical fix lifecycle decisions (approve / reject).

Human decisions are stored on the contract's ``approval_status`` and, when a
fix exists, on that fix's lifecycle state. Verification results are never
modified here.
"""

from __future__ import annotations

from pathlib import Path

from app.core.models import FixLifecycleResponse, RunRecord
from app.fixes.approval_flow import (
    FixApplicationError,
    TargetMissingError,
    hash_target_file,
)
from app.fixes.lifecycle import LifecycleError, require_transition
from app.storage import history_db, run_state


def _repository_path_for(run_id: str, record: RunRecord) -> Path:
    context = run_state.get_verification_context(run_id)
    if context is not None:
        return Path(context.repository_path).resolve()
    return Path(record.repository_path).resolve()


def _target_hash_for_approval(
    run_id: str,
    record: RunRecord,
    contract_id: str,
    fix,
    expected_hash: str | None,
) -> str | None:
    """Validate the target hash at approval time.

    New fixes already carry the generation-time hash. A migrated legacy fix may
    not have one; in that case the current hash is captured as the baseline so
    the immediate pre-apply check still protects the write.
    """

    repository_path = _repository_path_for(run_id, record)

    try:
        current_hash = hash_target_file(
            repository_path,
            fix.target_file,
        )
    except TargetMissingError as exc:
        raise LifecycleError(
            "target_missing",
            (
                "The target file for this fix is no longer available. "
                "Ask for a new scan before approving it."
            ),
        ) from exc
    except FixApplicationError as exc:
        raise LifecycleError(
            exc.code,
            "The target file for this fix could not be validated.",
        ) from exc

    if expected_hash is None:
        return current_hash

    if current_hash != expected_hash:
        raise LifecycleError(
            "stale_target",
            (
                "The target file changed since verification. "
                "Ask for a new scan before approving this fix."
            ),
        )

    return expected_hash


def decide_fix(
    run_id: str,
    contract_id: str,
    decision: str,
    *,
    require_fix: bool,
) -> FixLifecycleResponse | None:
    """Record an approve/reject decision for one run-scoped contract."""

    if decision not in {"approved", "rejected"}:
        raise ValueError("decision must be 'approved' or 'rejected'")

    record = history_db.get_run_record(run_id)
    if record is None:
        raise LifecycleError(
            "run_not_found",
            f"Run '{run_id}' not found.",
            status_code=404,
        )

    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise LifecycleError(
            "contract_not_found",
            f"Contract '{contract_id}' is not part of run '{run_id}'.",
            status_code=404,
        )

    fix = history_db.get_fix(run_id, contract_id)

    if fix is None:
        if require_fix:
            raise LifecycleError(
                "no_fix",
                f"No stored fix exists for contract '{contract_id}'.",
            )

        # Compatibility path for seed/legacy contracts without a stored fix.
        history_db.set_contract_approval(
            run_id,
            contract_id,
            decision,
        )
        return None

    state = history_db.get_fix_state(run_id, contract_id)
    if state is None:
        raise LifecycleError(
            "no_fix",
            f"No stored fix exists for contract '{contract_id}'.",
        )

    require_transition(state.lifecycle_state, decision)

    target_hash: str | None = None
    if decision == "approved":
        target_hash = _target_hash_for_approval(
            run_id,
            record,
            contract_id,
            fix,
            state.target_file_hash,
        )

    updated = history_db.set_fix_decision(
        run_id,
        contract_id,
        decision,
        expected_states=(state.lifecycle_state,),
        target_file_hash=target_hash,
    )
    if not updated:
        raise LifecycleError(
            "invalid_transition",
            f"Fix '{contract_id}' changed state while processing this decision.",
        )

    new_state = history_db.get_fix_state(run_id, contract_id)
    assert new_state is not None
    return FixLifecycleResponse(
        run_id=run_id,
        contract_id=contract_id,
        approval_status=new_state.approval_status,
        lifecycle_state=new_state.lifecycle_state,
        lifecycle_reason=new_state.lifecycle_reason,
    )
