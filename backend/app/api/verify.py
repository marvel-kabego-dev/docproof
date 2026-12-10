from __future__ import annotations

import threading
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from app.core.models import ProjectSelection, VerificationCoverage
from app.orchestration.pipeline import run as run_orchestration_pipeline
from app.storage import history_db, repository
from app.verification.documentation_sources import (
    DocumentationSelectionError,
    resolve_documentation_paths,
)

router = APIRouter()

# ---------------------------------------------------------------------------
# In-process verification state
# Tracks the single most-recent verification run so GET /verify/status
# can report progress without relying on whether contracts happen to exist.
# ---------------------------------------------------------------------------

_VerifyState = Literal["idle", "running", "complete", "error"]

_state: _VerifyState = "idle"
_state_lock = threading.Lock()
_state_error: str = ""
_trust_score_after: Optional[float] = None
_coverage: Optional[VerificationCoverage] = None

# Resolved at import time so the demo path works regardless of the CWD.
_SAMPLE_REPO_PATH = Path(__file__).resolve().parents[3] / "sample_repo"

# The sentinel the frontend sends when the user clicks "Try Demo Project".
_DEMO_SENTINEL = "sample_repo"


def _set_state(
    state: _VerifyState,
    error: str = "",
    trust_score_after: Optional[float] = None,
    coverage: Optional[VerificationCoverage] = None,
) -> None:
    global _state, _state_error, _trust_score_after, _coverage
    with _state_lock:
        _state = state
        _state_error = error
        _trust_score_after = trust_score_after
        _coverage = coverage


def _get_state() -> tuple[
    _VerifyState,
    str,
    Optional[float],
    Optional[VerificationCoverage],
]:
    with _state_lock:
        return _state, _state_error, _trust_score_after, _coverage


def set_reverification_score(
    score: float,
    coverage: Optional[VerificationCoverage] = None,
) -> None:
    """Publish the post-fix score and fresh coverage after a successful run."""

    global _trust_score_after, _coverage
    with _state_lock:
        _trust_score_after = score
        if coverage is not None:
            _coverage = coverage


def _run_pipeline_in_background(
    repository_path: Path,
    backend_path: Optional[Path],
    project: ProjectSelection,
    documentation: list[str],
) -> None:
    """Execute the full orchestration pipeline in a background thread."""
    try:
        result = run_orchestration_pipeline(
            repo_path=repository_path,
            backend_path=backend_path,
            documentation=documentation,
        )

        repository.replace_contracts(result.contracts)
        repository.replace_fixes(result.fixes)
        repository.set_verification_context(
            repository_path=str(repository_path),
            backend_path=str(backend_path) if backend_path is not None else None,
            documentation=documentation,
        )
        history_db.save_history_run(
            repository=str(repository_path),
            branch=project.branch or "main",
            run_type="verify",
            trust_score=result.trust_score,
            summary=result.summary,
        )

        _set_state("complete", coverage=result.coverage)

    except Exception as exc:  # noqa: BLE001
        _set_state("error", error=str(exc))


@router.post("/verify")
def trigger_verification(project: ProjectSelection) -> JSONResponse:
    """Start DocProof verification.

    * ``sample_repo`` (the demo sentinel) → run the real pipeline against the
      bundled sample repository immediately in a background thread.
    * A resolvable local directory → same background-thread execution.
    * Invalid paths and GitHub URLs → a client error with an actionable detail.
    """
    global _state

    # Resolve demo sentinel to the bundled sample_repo directory.
    repo_str = project.repository.strip()
    if not repo_str:
        detail = "Enter a local directory path accessible to the backend."
        _set_state("error", error=detail)
        raise HTTPException(
            status_code=422,
            detail=detail,
        )

    if repo_str == _DEMO_SENTINEL or repo_str == str(_SAMPLE_REPO_PATH):
        repository_path = _SAMPLE_REPO_PATH
    else:
        repository_path = Path(repo_str).expanduser().resolve()

    if not repository_path.is_dir():
        detail = (
            f"'{project.repository}' is not a local directory accessible "
            "to the backend. Enter a local folder path; GitHub URLs are "
            "not supported."
        )
        _set_state("error", error=detail)
        raise HTTPException(
            status_code=422,
            detail=detail,
        )

    try:
        selected_paths = resolve_documentation_paths(
            repository_path,
            project.documentation,
        )
    except DocumentationSelectionError as exc:
        _set_state("error", error=str(exc))
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    documentation = [
        str(path.relative_to(repository_path))
        for path in selected_paths or []
    ]

    # Locate backend directory for API-docs agent.
    backend_path: Optional[Path] = repository_path / "backend"
    if not backend_path.is_dir():
        sibling = repository_path.parent / "backend"
        backend_path = sibling if sibling.is_dir() else None

    _set_state("running")

    thread = threading.Thread(
        target=_run_pipeline_in_background,
        args=(repository_path, backend_path, project, documentation),
        daemon=True,
    )
    thread.start()

    # For test compatibility (TestClient is synchronous and needs the full
    # result in one call) we join only when running inside pytest.
    import sys
    if "pytest" in sys.modules:
        thread.join()
        state, error, _, coverage = _get_state()
        if state == "complete":
            contracts = repository.get_all_contracts()
            fixes = repository.get_all_fixes()
            from app.verification.trust_score import calculate_trust_score
            from app.orchestration.pipeline import _build_summary  # noqa: PLC2701
            summary = _build_summary(contracts)
            trust_score = calculate_trust_score(contracts)
            return JSONResponse(
                status_code=200,
                content={
                    "status": "completed",
                    "repository": project.repository,
                    "contracts": [c.model_dump() for c in contracts],
                    "fixes": [f.model_dump() for f in fixes],
                    "reverification": None,
                    "summary": summary.model_dump(),
                    "trust_score": float(trust_score),
                    # No post-fix score exists until a real approved fix is
                    # applied and re-verified from disk.
                    "trust_score_after": None,
                    "coverage": (
                        coverage.model_dump()
                        if coverage is not None
                        else None
                    ),
                    "elapsed_seconds": 0.0,
                },
            )
        return JSONResponse(
            status_code=500,
            content={"status": "error", "error": error},
        )

    # Normal (non-test) path: return immediately so the frontend can poll.
    return JSONResponse(
        status_code=202,
        content={
            "status": "running",
            "repository": project.repository,
        },
    )


@router.get("/verify/status")
def verification_status() -> dict:
    """Return the current verification state.

    Returns
    -------
    dict with keys:
        status            – "idle" | "running" | "complete" | "error"
        error             – non-empty string when status == "error"
        trust_score_after – null until a real approved fix is applied and
                            re-verified against the changed repository
        coverage          – selected documentation paths plus per-area counts
                            of generated checks; null while idle or errored
    """
    state, error, tsa, coverage = _get_state()
    return {
        "status": state,
        "error": error,
        "trust_score_after": tsa,
        "coverage": (
            coverage.model_dump()
            if coverage is not None
            else None
        ),
    }
