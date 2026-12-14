from __future__ import annotations

from typing import List

from fastapi import APIRouter, HTTPException

from app.api.legacy import latest_run_id_or_404
from app.core.models import DocumentationContract
from app.storage import history_db

router = APIRouter()


@router.get("/contracts", response_model=List[DocumentationContract])
def get_contracts() -> List[DocumentationContract]:
    run_id = latest_run_id_or_404()
    return history_db.get_contracts(run_id)


@router.get("/contracts/{contract_id}", response_model=DocumentationContract)
def get_contract(contract_id: str) -> DocumentationContract:
    run_id = latest_run_id_or_404()
    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=404,
            detail=f"Contract '{contract_id}' not found.",
        )
    return contract
