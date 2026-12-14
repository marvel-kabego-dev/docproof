from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.api.legacy import latest_run_id_or_404
from app.core.models import DocumentationContract
from app.fixes.lifecycle import LifecycleError
from app.runs import lifecycle
from app.storage import history_db

router = APIRouter()


def _decide(
    contract_id: str,
    decision: str,
) -> DocumentationContract:
    run_id = latest_run_id_or_404()
    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=404,
            detail=f"Contract '{contract_id}' not found.",
        )

    try:
        lifecycle.decide_fix(
            run_id,
            contract_id,
            decision,
            require_fix=False,
        )
    except LifecycleError as exc:
        # Legacy responses keep a string detail for the current frontend.
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
        ) from exc

    updated = history_db.get_contract(run_id, contract_id)
    assert updated is not None
    return updated


@router.post("/approve/{contract_id}", response_model=DocumentationContract)
def approve_contract(contract_id: str) -> DocumentationContract:
    """Record human approval on the latest run only.

    Approval does not apply the fix, re-run verification, change the contract
    result, or update the trust score. Re-verification is a separate route.
    """

    return _decide(contract_id, "approved")


@router.post("/reject/{contract_id}", response_model=DocumentationContract)
def reject_contract(contract_id: str) -> DocumentationContract:
    """Record human rejection on the latest run only."""

    return _decide(contract_id, "rejected")
