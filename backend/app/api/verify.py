from __future__ import annotations

import threading

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import JSONResponse

from app.api.legacy import (
    LEGACY_COLLECTION_PATH,
    apply_legacy_headers,
    legacy_header_values,
    legacy_http_exception,
)
from app.core.models import ProjectSelection
from app.runs import service
from app.storage import history_db, run_state

router = APIRouter()

# A validation failure happens before a run exists. Keep the historical
# process-local status so the current frontend can still show why a start
# request was rejected.
_state_lock = threading.Lock()
_last_error: str = ""


def _set_error(error: str) -> None:
    global _last_error
    with _state_lock:
        _last_error = error


def _get_error() -> str:
    with _state_lock:
        return _last_error


def reset_state() -> None:
    """Clear process-local verification status. Used at startup and by tests."""

    _set_error("")


@router.post("/verify")
def trigger_verification(project: ProjectSelection) -> JSONResponse:
    """Start verification through the run-scoped storage layer.

    The legacy response shape is preserved. In normal operation the pipeline
    runs in a background thread and this endpoint returns ``202``; with the
    injectable synchronous test executor it returns the completed result.
    """

    try:
        run_id, handle = service.start_run(project)
    except HTTPException as exc:
        if exc.status_code == 422:
            _set_error(str(exc.detail))
        raise legacy_http_exception(
            exc.status_code,
            str(exc.detail),
            LEGACY_COLLECTION_PATH,
        ) from exc

    _set_error("")
    successor_path = f"/runs/{run_id}"
    headers = legacy_header_values(successor_path)

    if handle.synchronous:
        status_code, body = service.legacy_verify_response(run_id, project)
        return JSONResponse(
            status_code=status_code,
            content=body,
            headers=headers,
        )

    return JSONResponse(
        status_code=202,
        content={
            "status": "running",
            "repository": project.repository,
        },
        headers={"Location": successor_path, **headers},
    )


@router.get("/verify/status")
def verification_status(response: Response) -> dict:
    """Return the status of the most recently created run."""

    error = _get_error()
    run_id = run_state.get_latest_run_id()
    record = history_db.get_run_record(run_id) if run_id is not None else None
    successor_path = (
        f"/runs/{run_id}"
        if record is not None
        else LEGACY_COLLECTION_PATH
    )
    apply_legacy_headers(response, successor_path)

    if error:
        return {
            "status": "error",
            "error": error,
            "trust_score_after": None,
            "coverage": None,
        }

    if record is None:
        return {
            "status": "idle",
            "error": "",
            "trust_score_after": None,
            "coverage": None,
        }

    if record.status == "failed":
        return {
            "status": "error",
            "error": record.to_public_dict()["error"],
            "trust_score_after": None,
            "coverage": None,
        }

    if record.status != "completed":
        return {
            "status": "running",
            "error": "",
            "trust_score_after": None,
            "coverage": None,
        }

    run_type = history_db.get_run_type(run_id)
    return {
        "status": "complete",
        "error": "",
        "trust_score_after": (
            record.trust_score if run_type == "reverify" else None
        ),
        "coverage": (
            record.coverage.model_dump()
            if record.coverage is not None
            else None
        ),
    }
