from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException

from app.api.verify import set_reverification_score
from app.core.models import DocumentationContract, FixSuggestion
from app.fixes.approval_flow import (
    FixApplicationError,
    apply_fix,
    rollback_fix,
)
from app.orchestration.pipeline import (
    run as run_orchestration_pipeline,
)
from app.storage import history_db, repository
from app.verification.coverage import build_coverage
from app.verification.trust_score import calculate_trust_score


router = APIRouter()


def _source_file(source: str) -> str:
    """Return the file portion of a contract source such as ``README.md#L42``."""

    return source.split("#", 1)[0]


def _normalise_claim(claim: str) -> str:
    """Normalise whitespace and common Markdown list markers for comparison."""

    return " ".join(claim.strip().lstrip("-* ").split())


def _candidate_pool(
    contract: DocumentationContract,
    fix: FixSuggestion,
    fresh_contracts: list[DocumentationContract],
) -> list[DocumentationContract]:
    """Return fresh contracts tied to the original claim or approved patch.

    A file/line match alone is insufficient: edits can move an unrelated claim
    onto the original line. A candidate must also retain the original claim,
    retain its stable id, or match a line added by the approved diff.
    """

    source_file = _source_file(contract.source)
    fix_lines = {
        _normalise_claim(line[1:])
        for line in fix.diff.splitlines()
        if line.startswith("+") and not line.startswith("+++ ")
    }
    known_claims = {
        _normalise_claim(contract.claim),
        *fix_lines,
    }

    return [
        candidate
        for candidate in fresh_contracts
        if (
            candidate.area == contract.area
            and _source_file(candidate.source) == source_file
            and (
                candidate.id == contract.id
                or _normalise_claim(candidate.claim) in known_claims
            )
        )
    ]


def _select_verified_candidate(
    pool: list[DocumentationContract],
    contract: DocumentationContract,
) -> DocumentationContract | None:
    """Return the single freshly passing contract equivalent to *contract*.

    Returns ``None`` when the location is still failing, no equivalent fresh
    finding exists, or the pool is ambiguous.  Callers must treat ``None`` as a
    failed re-verification rather than assuming success.
    """

    if not pool:
        return None

    if any(
        candidate.status in {"fail", "warning"}
        for candidate in pool
    ):
        return None

    passing = [
        candidate
        for candidate in pool
        if candidate.status == "pass"
    ]

    if len(passing) == 1:
        return passing[0]

    # Multiple passing contracts share the location.  Only the original id can
    # disambiguate them reliably; otherwise fail closed.
    by_id = [
        candidate
        for candidate in passing
        if candidate.id == contract.id
    ]

    if len(by_id) == 1:
        return by_id[0]

    return None


@router.post("/reverify/{contract_id}")
def reverify_contract(contract_id: str) -> dict:
    """Apply one approved fix and verify the real changed repository.

    This is the only canonical re-verification endpoint.  It requires human
    approval, a stored fix, and a valid verification context; it applies the
    fix to disk, re-scans the changed files, and persists the fresh result only
    when the original discrepancy is resolved.
    """

    # ------------------------------------------------------------
    # 1. Contract must exist
    # ------------------------------------------------------------

    contract = repository.get_contract(contract_id)

    if contract is None:
        raise HTTPException(
            status_code=404,
            detail=f"Contract '{contract_id}' not found.",
        )

    # ------------------------------------------------------------
    # 2. Human approval is required
    # ------------------------------------------------------------

    if (
        contract.approvalStatus != "approved"
        or contract.approved is not True
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Contract '{contract_id}' must be approved "
                "before reverification."
            ),
        )

    # ------------------------------------------------------------
    # 3. Retrieve exact approved fix
    # ------------------------------------------------------------

    fix = repository.get_fix(contract_id)

    if fix is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"No stored fix exists for contract "
                f"'{contract_id}'. Run verification first."
            ),
        )

    # ------------------------------------------------------------
    # 4. Retrieve repository context
    # ------------------------------------------------------------

    context = repository.get_verification_context()

    if context is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "No verification context exists. "
                "Run verification first."
            ),
        )

    repository_path = Path(
        context.repository_path
    ).resolve()

    if not repository_path.is_dir():
        raise HTTPException(
            status_code=409,
            detail=(
                "The repository used for verification "
                "is no longer available."
            ),
        )

    backend_path = (
        Path(context.backend_path).resolve()
        if context.backend_path
        else None
    )

    # ------------------------------------------------------------
    # 5. Snapshot state and score BEFORE modifying files
    # ------------------------------------------------------------

    previous_contracts = repository.get_all_contracts()
    previous_fixes = repository.get_all_fixes()

    trust_score_before = calculate_trust_score(
        previous_contracts
    )

    # ------------------------------------------------------------
    # 6. Physically apply the approved fix
    # ------------------------------------------------------------

    try:
        applied_fix = apply_fix(
            repository_path,
            fix,
        )

    except FixApplicationError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=(
                "The approved fix could not be written to disk. "
                "No verification state was changed."
            ),
        ) from exc

    # ------------------------------------------------------------
    # 7. Fresh verification from the changed filesystem
    # ------------------------------------------------------------

    try:
        fresh_result = run_orchestration_pipeline(
            repo_path=repository_path,
            backend_path=backend_path,
            documentation=context.documentation or None,
        )

    except Exception as exc:
        rollback_fix(applied_fix)

        raise HTTPException(
            status_code=500,
            detail=(
                "Fresh verification failed. "
                "The file change was rolled back."
            ),
        ) from exc

    fresh_contracts = fresh_result.contracts
    trust_score_after = fresh_result.trust_score
    fresh_coverage = fresh_result.coverage or build_coverage(
        fresh_contracts,
        documentation=context.documentation or None,
        scope=(
            "selected"
            if context.documentation
            else "repository_default"
        ),
    )

    # ------------------------------------------------------------
    # 8. Decide from fresh results whether the discrepancy is resolved
    # ------------------------------------------------------------

    pool = _candidate_pool(contract, fix, fresh_contracts)

    verified_contract = _select_verified_candidate(
        pool,
        contract,
    )

    if verified_contract is None:
        rollback_fix(applied_fix)

        raise HTTPException(
            status_code=409,
            detail=(
                "The approved fix could not be matched to a single "
                "fresh, passing verification result. "
                "The file change was rolled back."
            ),
        )

    if trust_score_after < trust_score_before:
        rollback_fix(applied_fix)

        raise HTTPException(
            status_code=409,
            detail=(
                "The approved fix did not pass fresh verification. "
                "The file change was rolled back."
            ),
        )

    # ------------------------------------------------------------
    # 9. Mark ONLY the freshly verified equivalent contract
    # ------------------------------------------------------------

    marked_verified = verified_contract.model_copy(
        update={
            "approvalStatus": "approved",
            "approved": True,
            "reverified": True,
        }
    )

    persisted_contracts = []

    for candidate in fresh_contracts:
        if candidate.id == verified_contract.id:
            candidate = marked_verified

        persisted_contracts.append(candidate)

    # ------------------------------------------------------------
    # 10. Persist REAL post-edit results
    # ------------------------------------------------------------

    history_run_id = history_db.new_history_run_id()

    try:
        repository.replace_contracts(
            persisted_contracts
        )

        repository.replace_fixes(
            fresh_result.fixes
        )

        history_branch = (
            history_db.get_latest_branch(
                str(repository_path)
            )
            or "main"
        )

        history_db.save_history_run(
            repository=str(repository_path),
            branch=history_branch,
            run_type="reverify",
            trust_score=trust_score_after,
            summary=fresh_result.summary,
            run_id=history_run_id,
        )

    except Exception as exc:
        # Never leave the store or the repository describing a result that
        # could not be persisted.
        repository.replace_contracts(previous_contracts)
        repository.replace_fixes(previous_fixes)
        rollback_fix(applied_fix)

        try:
            history_db.delete_history_run(history_run_id)
        except Exception as cleanup_exc:
            raise HTTPException(
                status_code=500,
                detail=(
                    "Persisting the re-verification result failed, and its "
                    "history entry could not be removed. The file change was "
                    "rolled back."
                ),
            ) from cleanup_exc

        raise HTTPException(
            status_code=500,
            detail=(
                "Persisting the re-verification result failed. "
                "The file change was rolled back."
            ),
        ) from exc

    set_reverification_score(
        trust_score_after,
        coverage=fresh_coverage,
    )

    # ------------------------------------------------------------
    # 11. Return real verification result
    # ------------------------------------------------------------

    response = marked_verified.model_dump()
    response.update(
        {
            "contract_id": contract_id,
            "verified_contract_id": verified_contract.id,
            "verified_from_disk": True,
            "file_changed": applied_fix.changed,
            "target_file": fix.target_file,
            "summary": fresh_result.summary.model_dump(),
            "coverage": fresh_coverage.model_dump(),
            "trust_score_before": trust_score_before,
            "trust_score": trust_score_after,
            "applied_fix_count": 1,
        }
    )

    return response
