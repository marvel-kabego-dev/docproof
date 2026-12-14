from __future__ import annotations

from typing import List

from fastapi import APIRouter

from app.api.legacy import latest_run_id_or_404
from app.core.models import FixSuggestion
from app.storage import history_db

router = APIRouter()


@router.get("/fixes", response_model=List[FixSuggestion])
def get_fixes() -> List[FixSuggestion]:
    """Return fix suggestions from the most recently created run."""

    run_id = latest_run_id_or_404()
    return history_db.get_fixes(run_id)
