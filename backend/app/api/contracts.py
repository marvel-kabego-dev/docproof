from __future__ import annotations

from typing import List

from fastapi import APIRouter, Response

from app.api.legacy import (
    apply_legacy_headers,
    latest_run_id_or_404,
    legacy_http_exception,
)
from app.core.models import DocumentationContract
from app.storage import history_db

router = APIRouter()


@router.get("/contracts", response_model=List[DocumentationContract])
def get_contracts(response: Response) -> List[DocumentationContract]:
    run_id = latest_run_id_or_404()
    apply_legacy_headers(response, f"/runs/{run_id}/contracts")
    return history_db.get_contracts(run_id)


@router.get("/contracts/{contract_id}", response_model=DocumentationContract)
def get_contract(
    contract_id: str,
    response: Response,
) -> DocumentationContract:
    run_id = latest_run_id_or_404()
    successor_path = f"/runs/{run_id}/contracts/{contract_id}"
    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise legacy_http_exception(
            404,
            f"Contract '{contract_id}' not found.",
            successor_path,
        )
    apply_legacy_headers(response, successor_path)
    return contract
