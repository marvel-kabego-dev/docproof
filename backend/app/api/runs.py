from __future__ import annotations

from typing import List

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from app.core.models import (
    DocumentationContract,
    FixLifecycleResponse,
    FixSuggestion,
    ProjectSelection,
    RunStatus,
    TrustScoreResponse,
)
from app.fixes.lifecycle import LifecycleError
from app.runs import lifecycle, reverification, service
from app.storage import history_db

router = APIRouter()


def _require_run(run_id: str):
    record = history_db.get_run_record(run_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Run '{run_id}' not found.",
        )
    return record


def _require_contract(run_id: str, contract_id: str):
    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Contract '{contract_id}' is not part of run '{run_id}'."
            ),
        )
    return contract


def _lifecycle_http(exc: LifecycleError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={
            "code": exc.code,
            "message": exc.message,
        },
    )


@router.post("/runs")
def create_run(project: ProjectSelection) -> JSONResponse:
    """Start a verification run and return an accepted response."""

    run_id, _ = service.start_run(project)
    return JSONResponse(
        status_code=202,
        content={
            "run_id": run_id,
            "status": "running",
            "location": f"/runs/{run_id}",
        },
        headers={"Location": f"/runs/{run_id}"},
    )


@router.get("/runs")
def list_runs(
    status: RunStatus | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> List[dict]:
    """Return run history newest first. Defaults to completed runs."""

    effective_status = status or "completed"
    records = history_db.list_run_records(
        status=effective_status,
        limit=limit,
    )
    return [record.to_public_dict() for record in records]


@router.get("/runs/{run_id}")
def get_run(run_id: str) -> dict:
    record = _require_run(run_id)
    return record.to_public_dict()


@router.get(
    "/runs/{run_id}/contracts",
    response_model=List[DocumentationContract],
)
def get_run_contracts(run_id: str) -> List[DocumentationContract]:
    _require_run(run_id)
    return history_db.get_contracts(run_id)


@router.get(
    "/runs/{run_id}/contracts/{contract_id}",
    response_model=DocumentationContract,
)
def get_run_contract(
    run_id: str,
    contract_id: str,
) -> DocumentationContract:
    _require_run(run_id)
    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Contract '{contract_id}' is not part of run '{run_id}'."
            ),
        )
    return contract


@router.get(
    "/runs/{run_id}/fixes",
    response_model=List[FixSuggestion],
)
def get_run_fixes(run_id: str) -> List[FixSuggestion]:
    _require_run(run_id)
    return history_db.get_fixes(run_id)


@router.get(
    "/runs/{run_id}/trust-score",
    response_model=TrustScoreResponse,
)
def get_run_trust_score(run_id: str) -> TrustScoreResponse:
    record = _require_run(run_id)
    if record.trust_score is None:
        raise HTTPException(
            status_code=409,
            detail=f"Run '{run_id}' has no trust score yet.",
        )
    return TrustScoreResponse(score=record.trust_score)


@router.post(
    "/runs/{run_id}/contracts/{contract_id}/approve",
    response_model=FixLifecycleResponse,
)
def approve_run_contract(
    run_id: str,
    contract_id: str,
) -> FixLifecycleResponse:
    """Approve exactly one fix inside exactly one run."""

    _require_run(run_id)
    _require_contract(run_id, contract_id)

    try:
        response = lifecycle.decide_fix(
            run_id,
            contract_id,
            "approved",
            require_fix=True,
        )
    except LifecycleError as exc:
        raise _lifecycle_http(exc) from exc

    assert response is not None
    return response


@router.post(
    "/runs/{run_id}/contracts/{contract_id}/reject",
    response_model=FixLifecycleResponse,
)
def reject_run_contract(
    run_id: str,
    contract_id: str,
) -> FixLifecycleResponse:
    """Reject exactly one fix inside exactly one run."""

    _require_run(run_id)
    _require_contract(run_id, contract_id)

    try:
        response = lifecycle.decide_fix(
            run_id,
            contract_id,
            "rejected",
            require_fix=True,
        )
    except LifecycleError as exc:
        raise _lifecycle_http(exc) from exc

    assert response is not None
    return response


@router.post(
    "/runs/{run_id}/contracts/{contract_id}/reverify",
    status_code=202,
)
def reverify_run_contract(
    run_id: str,
    contract_id: str,
) -> JSONResponse:
    """Start an asynchronous re-verification and return its successor run."""

    _require_run(run_id)
    _require_contract(run_id, contract_id)

    try:
        launch = reverification.start_reverification(
            run_id,
            contract_id,
        )
    except LifecycleError as exc:
        raise _lifecycle_http(exc) from exc

    location = f"/runs/{launch.successor_run_id}"
    return JSONResponse(
        status_code=202,
        content={
            "successor_run_id": launch.successor_run_id,
            "origin_run_id": launch.origin_run_id,
            "target_contract_id": launch.target_contract_id,
            "location": location,
        },
        headers={"Location": location},
    )
