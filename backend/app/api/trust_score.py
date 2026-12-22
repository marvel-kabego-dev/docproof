from __future__ import annotations

from fastapi import APIRouter, Response

from app.api.legacy import apply_legacy_headers, latest_run_id_or_404
from app.core.models import TrustScoreResponse
from app.storage import history_db
from app.verification.trust_score import calculate_trust_score

router = APIRouter()


@router.get("/trust-score", response_model=TrustScoreResponse)
def get_trust_score(response: Response) -> TrustScoreResponse:
    run_id = latest_run_id_or_404()
    apply_legacy_headers(response, f"/runs/{run_id}/trust-score")
    contracts = history_db.get_contracts(run_id)
    return TrustScoreResponse(score=calculate_trust_score(contracts))
