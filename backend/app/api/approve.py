from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.core.models import DocumentationContract
from app.storage import repository

router = APIRouter()


@router.post("/approve/{contract_id}", response_model=DocumentationContract)
def approve_contract(contract_id: str) -> DocumentationContract:
    """Record human approval only.

    Approval does not apply the fix, re-run verification, change the contract
    status, or update the trust score.  Those things happen only when the fix
    is re-verified against the changed repository by
    ``POST /reverify/{contract_id}``.
    """

    contract = repository.approve_contract(contract_id)
    if contract is None:
        raise HTTPException(status_code=404, detail=f"Contract '{contract_id}' not found.")
    return contract


@router.post("/reject/{contract_id}", response_model=DocumentationContract)
def reject_contract(contract_id: str) -> DocumentationContract:
    """Record human rejection only; verification state is unchanged."""

    contract = repository.reject_contract(contract_id)
    if contract is None:
        raise HTTPException(status_code=404, detail=f"Contract '{contract_id}' not found.")
    return contract
