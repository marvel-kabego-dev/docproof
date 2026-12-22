from __future__ import annotations

from fastapi import APIRouter, Response

from app.api.legacy import (
    apply_legacy_headers,
    latest_run_id_or_404,
    legacy_http_exception,
)
from app.fixes.lifecycle import LifecycleError
from app.runs import reverification
from app.storage import history_db

router = APIRouter()


@router.post("/reverify/{contract_id}")
def reverify_contract(
    contract_id: str,
    response: Response,
) -> dict:
    """Transitional synchronous re-verification for the latest run.

    The shared implementation snapshots the file, persists the successor run,
    applies and verifies the fix, and records confirmation or rollback. This
    adapter waits for completion and keeps the historical response shape until
    the frontend moves to the canonical asynchronous route.
    """

    run_id = latest_run_id_or_404()
    successor_path = f"/runs/{run_id}/contracts/{contract_id}/reverify"
    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise legacy_http_exception(
            404,
            f"Contract '{contract_id}' not found.",
            successor_path,
        )

    try:
        result = reverification.reverify_synchronously(
            run_id,
            contract_id,
        )
    except LifecycleError as exc:
        raise legacy_http_exception(
            exc.status_code,
            exc.message,
            successor_path,
        ) from exc

    if result.outcome != "confirmed":
        raise legacy_http_exception(
            result.status_code,
            result.message,
            successor_path,
        )

    apply_legacy_headers(response, successor_path)
    return result.legacy_body()
