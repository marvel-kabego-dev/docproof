from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.api.legacy import latest_run_id_or_404
from app.fixes.lifecycle import LifecycleError
from app.runs import reverification
from app.storage import history_db

router = APIRouter()


@router.post("/reverify/{contract_id}")
def reverify_contract(contract_id: str) -> dict:
    """Transitional synchronous re-verification for the latest run.

    The shared implementation snapshots the file, persists the successor run,
    applies and verifies the fix, and records confirmation or rollback. This
    adapter waits for completion and keeps the historical response shape until
    the frontend moves to the canonical asynchronous route.
    """

    run_id = latest_run_id_or_404()
    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=404,
            detail=f"Contract '{contract_id}' not found.",
        )

    try:
        result = reverification.reverify_synchronously(
            run_id,
            contract_id,
        )
    except LifecycleError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
        ) from exc

    if result.outcome != "confirmed":
        raise HTTPException(
            status_code=result.status_code,
            detail=result.message,
        )

    return result.legacy_body()
