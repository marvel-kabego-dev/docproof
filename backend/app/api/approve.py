from __future__ import annotations

from fastapi import APIRouter, Response

from app.api.legacy import (
    apply_legacy_headers,
    latest_run_id_or_404,
    legacy_http_exception,
)
from app.core.models import DocumentationContract
from app.fixes.lifecycle import LifecycleError
from app.runs import lifecycle
from app.storage import history_db

router = APIRouter()


def _decide(
    contract_id: str,
    decision: str,
    response: Response,
) -> DocumentationContract:
    run_id = latest_run_id_or_404()
    action = "approve" if decision == "approved" else "reject"
    successor_path = f"/runs/{run_id}/contracts/{contract_id}/{action}"
    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise legacy_http_exception(
            404,
            f"Contract '{contract_id}' not found.",
            successor_path,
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
        raise legacy_http_exception(
            exc.status_code,
            exc.message,
            successor_path,
        ) from exc

    apply_legacy_headers(response, successor_path)
    updated = history_db.get_contract(run_id, contract_id)
    assert updated is not None
    return updated


@router.post("/approve/{contract_id}", response_model=DocumentationContract)
def approve_contract(
    contract_id: str,
    response: Response,
) -> DocumentationContract:
    """Record human approval on the latest run only.

    Approval does not apply the fix, re-run verification, change the contract
    result, or update the trust score. Re-verification is a separate route.
    """

    return _decide(contract_id, "approved", response)


@router.post("/reject/{contract_id}", response_model=DocumentationContract)
def reject_contract(
    contract_id: str,
    response: Response,
) -> DocumentationContract:
    """Record human rejection on the latest run only."""

    return _decide(contract_id, "rejected", response)
