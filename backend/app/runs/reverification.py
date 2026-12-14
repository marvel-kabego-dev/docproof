"""Asynchronous, crash-safe re-verification of one approved fix.

The request path validates the run, contract, fix, approval state, and target
hash, snapshots the file, records ``applying``, persists the successor run as
``running``, and only then submits the file write and fresh scan. Failures
restore the file and record a safe ``rolled_back`` outcome on both the origin
fix and the successor run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from app.core.models import (
    DocumentationContract,
    FixSuggestion,
    RunRecord,
    VerificationContext,
    VerificationCoverage,
    VerificationSummary,
)
from app.core.run_record import create_run_record
from app.fixes.approval_flow import (
    FixApplicationError,
    FixSnapshot,
    InvalidTargetError,
    RepositoryUnavailableError,
    StaleTargetError,
    TargetMissingError,
    resolve_target,
    restore_snapshot,
    snapshot_fix,
    write_fix_snapshot,
)
from app.fixes.lifecycle import LifecycleError
from app.orchestration.pipeline import run as run_orchestration_pipeline
from app.runs import service
from app.runs.execution import (
    ExecutionHandle,
    Executor,
    get_executor,
)
from app.storage import history_db, run_state
from app.verification.coverage import build_coverage
from app.verification.trust_score import calculate_trust_score

_SAFE_FAILURE_ERROR = "The re-verification did not complete."


@dataclass(frozen=True)
class ReverificationStart:
    """Everything needed to execute one prepared re-verification."""

    successor_run_id: str
    successor_record: RunRecord
    origin_run_id: str
    target_contract_id: str
    origin_contract: DocumentationContract
    fix: FixSuggestion
    repository_path: Path
    backend_path: Path | None
    documentation: list[str]
    branch: str
    snapshot: FixSnapshot
    expected_hash: str
    trust_score_before: float


@dataclass(frozen=True)
class ReverificationResult:
    """Outcome of one re-verification execution."""

    successor_run_id: str
    origin_run_id: str
    target_contract_id: str
    outcome: str
    status_code: int
    message: str | None
    target_file: str
    file_changed: bool
    verified_contract: DocumentationContract | None
    summary: VerificationSummary | None
    coverage: VerificationCoverage | None
    trust_score_before: float
    trust_score_after: float | None

    def legacy_body(self) -> dict:
        """Return the historical synchronous ``POST /reverify`` response."""

        if self.verified_contract is None:
            raise RuntimeError("A confirmed result has a verified contract.")

        body = self.verified_contract.model_dump()
        body.update(
            {
                "contract_id": self.target_contract_id,
                "run_id": self.successor_run_id,
                "origin_run_id": self.origin_run_id,
                "verified_contract_id": self.verified_contract.id,
                "verified_from_disk": True,
                "file_changed": self.file_changed,
                "target_file": self.target_file,
                "summary": (
                    self.summary.model_dump()
                    if self.summary is not None
                    else None
                ),
                "coverage": (
                    self.coverage.model_dump()
                    if self.coverage is not None
                    else None
                ),
                "trust_score_before": self.trust_score_before,
                "trust_score": self.trust_score_after,
                "applied_fix_count": 1,
            }
        )
        return body


@dataclass(frozen=True)
class ReverificationLaunch:
    """Accepted asynchronous re-verification handle."""

    successor_run_id: str
    origin_run_id: str
    target_contract_id: str
    handle: ExecutionHandle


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
    """Return fresh contracts tied to the original claim or approved patch."""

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
    """Return the single freshly passing contract equivalent to *contract*."""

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

    by_id = [
        candidate
        for candidate in passing
        if candidate.id == contract.id
    ]

    if len(by_id) == 1:
        return by_id[0]

    return None


def _fail(
    start: ReverificationStart,
    *,
    reason: str,
    message: str,
    status_code: int,
    restore_file: bool,
    file_changed: bool = False,
) -> ReverificationResult:
    """Restore the file when needed and record a safe rollback outcome."""

    rollback_failed = False
    if restore_file:
        try:
            restore_snapshot(start.snapshot)
        except (OSError, FixApplicationError) as exc:
            rollback_failed = True
            reason = "rollback_failed"
            message = (
                "The repository could not be restored to its original state. "
                "Manual intervention is required."
            )
            status_code = 500

    outcome = "rollback_failed" if rollback_failed else "rolled_back"
    failed_record = start.successor_record.model_copy(
        update={
            "status": "failed",
            "error": _SAFE_FAILURE_ERROR,
            "summary": None,
            "trust_score": None,
            "coverage": None,
            "finished_at": datetime.now(timezone.utc),
            "reverification_outcome": outcome,
            "reverification_reason": reason,
        }
    )

    try:
        history_db.save_run_record(
            failed_record,
            run_type="reverify",
        )
    except Exception:  # noqa: BLE001 - best effort failure recording
        pass

    if rollback_failed:
        try:
            history_db.set_fix_lifecycle(
                start.origin_run_id,
                start.target_contract_id,
                "applying",
                expected_states=("applying",),
                reason="rollback_failed",
                clear_backup=False,
            )
        except Exception:  # noqa: BLE001 - best effort failure recording
            pass
    else:
        try:
            history_db.set_fix_lifecycle(
                start.origin_run_id,
                start.target_contract_id,
                "rolled_back",
                expected_states=("applying",),
                reason=reason,
                clear_backup=True,
            )
        except Exception:  # noqa: BLE001 - best effort failure recording
            pass

    return ReverificationResult(
        successor_run_id=start.successor_run_id,
        origin_run_id=start.origin_run_id,
        target_contract_id=start.target_contract_id,
        outcome=outcome,
        status_code=status_code,
        message=message,
        target_file=start.fix.target_file,
        file_changed=file_changed,
        verified_contract=None,
        summary=None,
        coverage=None,
        trust_score_before=start.trust_score_before,
        trust_score_after=None,
    )


def _cleanup_successor_children(successor_run_id: str) -> None:
    try:
        history_db.save_contracts(successor_run_id, [])
    except Exception:  # noqa: BLE001 - best effort cleanup
        pass

    try:
        history_db.save_fixes(successor_run_id, [])
    except Exception:  # noqa: BLE001 - best effort cleanup
        pass


def prepare_reverification(
    run_id: str,
    contract_id: str,
) -> ReverificationStart:
    """Validate one re-verification and persist its running successor."""

    record = history_db.get_run_record(run_id)
    if record is None:
        raise LifecycleError(
            "run_not_found",
            f"Run '{run_id}' not found.",
            status_code=404,
        )

    contract = history_db.get_contract(run_id, contract_id)
    if contract is None:
        raise LifecycleError(
            "contract_not_found",
            f"Contract '{contract_id}' is not part of run '{run_id}'.",
            status_code=404,
        )

    fix = history_db.get_fix(run_id, contract_id)
    if fix is None:
        raise LifecycleError(
            "no_fix",
            (
                f"No stored fix exists for contract '{contract_id}'. "
                "Run verification first."
            ),
        )

    state = history_db.get_fix_state(run_id, contract_id)
    if state is None:
        raise LifecycleError(
            "no_fix",
            (
                f"No stored fix exists for contract '{contract_id}'. "
                "Run verification first."
            ),
        )

    if state.lifecycle_state != "approved":
        if state.lifecycle_state in {"proposed", "rejected"}:
            raise LifecycleError(
                "approval_required",
                (
                    f"Contract '{contract_id}' must be approved "
                    "before reverification."
                ),
            )
        if state.lifecycle_state == "applying":
            raise LifecycleError(
                "reverification_in_progress",
                "Re-verification is already in progress for this fix.",
            )
        raise LifecycleError(
            "invalid_transition",
            (
                "This fix cannot be re-verified from its current "
                f"lifecycle state '{state.lifecycle_state}'."
            ),
        )

    context = run_state.get_verification_context(run_id)
    if context is None:
        raise LifecycleError(
            "no_verification_context",
            "No verification context exists. Run verification first.",
        )

    repository_path = Path(context.repository_path).resolve()
    if not repository_path.is_dir():
        raise LifecycleError(
            "repository_unavailable",
            "The repository used for verification is no longer available.",
        )

    backend_path = (
        Path(context.backend_path).resolve()
        if context.backend_path
        else service._locate_backend(repository_path)
    )

    expected_hash = state.target_file_hash
    if expected_hash is None:
        raise LifecycleError(
            "stale_target",
            (
                "The target file has no recorded fingerprint. "
                "Run a new scan before re-verification."
            ),
        )

    try:
        snapshot = snapshot_fix(repository_path, fix)
    except TargetMissingError as exc:
        raise LifecycleError(
            "target_missing",
            "The target file for this fix is no longer available.",
        ) from exc
    except InvalidTargetError as exc:
        raise LifecycleError(
            "invalid_target",
            "The fix target is not valid inside the repository.",
        ) from exc
    except RepositoryUnavailableError as exc:
        raise LifecycleError(
            "repository_unavailable",
            "The repository used for verification is no longer available.",
        ) from exc
    except FixApplicationError as exc:
        raise LifecycleError(
            "fix_application_failed",
            "The fix target could not be read safely.",
        ) from exc

    if snapshot.original_hash != expected_hash:
        raise LifecycleError(
            "stale_target",
            (
                "The target file changed since verification. "
                "Run a new scan before applying this fix."
            ),
        )

    trust_score_before = calculate_trust_score(
        history_db.get_contracts(run_id)
    )
    branch = (
        history_db.get_latest_branch(str(repository_path))
        or "main"
    )
    successor_run_id = history_db.new_history_run_id()
    successor_record = create_run_record(
        run_id=successor_run_id,
        repository_path=repository_path,
        documentation=context.documentation,
        documentation_scope=(
            "selected"
            if context.documentation
            else "repository_default"
        ),
        status="running",
        origin_run_id=run_id,
        target_contract_id=contract_id,
    )

    applied = history_db.set_fix_lifecycle(
        run_id,
        contract_id,
        "applying",
        expected_states=("approved",),
        backup_content=snapshot.original_content,
    )
    if not applied:
        raise LifecycleError(
            "invalid_transition",
            "The fix changed state while re-verification was starting.",
        )

    try:
        history_db.save_run_record(
            successor_record,
            branch=branch,
            run_type="reverify",
        )
    except Exception as exc:
        history_db.set_fix_lifecycle(
            run_id,
            contract_id,
            "rolled_back",
            expected_states=("applying",),
            reason="persistence_error",
            clear_backup=True,
        )
        raise LifecycleError(
            "persistence_error",
            (
                "Could not persist the re-verification run. "
                "No file change was made."
            ),
            status_code=500,
        ) from exc

    return ReverificationStart(
        successor_run_id=successor_run_id,
        successor_record=successor_record,
        origin_run_id=run_id,
        target_contract_id=contract_id,
        origin_contract=contract,
        fix=fix,
        repository_path=repository_path,
        backend_path=backend_path,
        documentation=list(context.documentation),
        branch=branch,
        snapshot=snapshot,
        expected_hash=expected_hash,
        trust_score_before=trust_score_before,
    )


def execute_reverification(
    start: ReverificationStart,
) -> ReverificationResult:
    """Apply the fix, rescan, and confirm or roll back the change."""

    try:
        applied = write_fix_snapshot(
            start.snapshot,
            start.fix,
            expected_hash=start.expected_hash,
        )
    except StaleTargetError:
        return _fail(
            start,
            reason="stale_target",
            message=(
                "The target file changed before it could be applied. "
                "No file change was made."
            ),
            status_code=409,
            restore_file=False,
        )
    except TargetMissingError:
        return _fail(
            start,
            reason="target_missing",
            message=(
                "The target file is no longer available. "
                "No file change was made."
            ),
            status_code=409,
            restore_file=False,
        )
    except FixApplicationError:
        return _fail(
            start,
            reason="fix_application_failed",
            message="The approved fix could not be applied safely.",
            status_code=409,
            restore_file=False,
        )
    except OSError:
        return _fail(
            start,
            reason="write_error",
            message=(
                "The approved fix could not be written to disk. "
                "The file change was rolled back."
            ),
            status_code=500,
            restore_file=True,
        )

    try:
        fresh_result = run_orchestration_pipeline(
            repo_path=start.repository_path,
            backend_path=start.backend_path,
            documentation=start.documentation or None,
        )
    except Exception:  # noqa: BLE001 - every failure is recorded safely
        return _fail(
            start,
            reason="verification_error",
            message=(
                "Fresh verification failed. "
                "The file change was rolled back."
            ),
            status_code=500,
            restore_file=True,
            file_changed=applied.changed,
        )

    fresh_contracts = fresh_result.contracts
    trust_score_after = fresh_result.trust_score
    fresh_coverage = fresh_result.coverage or build_coverage(
        fresh_contracts,
        documentation=start.documentation or None,
        scope=(
            "selected"
            if start.documentation
            else "repository_default"
        ),
    )

    pool = _candidate_pool(
        start.origin_contract,
        start.fix,
        fresh_contracts,
    )
    verified_contract = _select_verified_candidate(
        pool,
        start.origin_contract,
    )

    if verified_contract is None:
        return _fail(
            start,
            reason="verification_mismatch",
            message=(
                "The approved fix could not be matched to a single "
                "fresh, passing verification result. "
                "The file change was rolled back."
            ),
            status_code=409,
            restore_file=True,
            file_changed=applied.changed,
        )

    if trust_score_after < start.trust_score_before:
        return _fail(
            start,
            reason="verification_mismatch",
            message=(
                "The approved fix did not pass fresh verification. "
                "The file change was rolled back."
            ),
            status_code=409,
            restore_file=True,
            file_changed=applied.changed,
        )

    marked_verified = verified_contract.model_copy(
        update={
            "approvalStatus": "approved",
            "approved": True,
            "reverified": True,
        }
    )

    persisted_contracts = [
        marked_verified if candidate.id == verified_contract.id else candidate
        for candidate in fresh_contracts
    ]
    fresh_fixes = service.attach_target_hashes(
        fresh_result.fixes,
        start.repository_path,
    )

    completed_record = start.successor_record.model_copy(
        update={
            "status": "completed",
            "error": None,
            "summary": fresh_result.summary,
            "trust_score": trust_score_after,
            "coverage": fresh_coverage,
            "finished_at": datetime.now(timezone.utc),
            "reverification_outcome": "confirmed",
            "reverification_reason": None,
        }
    )

    try:
        history_db.save_contracts(
            start.successor_run_id,
            persisted_contracts,
        )
        history_db.save_fixes(
            start.successor_run_id,
            fresh_fixes,
        )
        history_db.save_run_record(
            completed_record,
            branch=start.branch,
            run_type="reverify",
        )
        confirmed = history_db.set_fix_lifecycle(
            start.origin_run_id,
            start.target_contract_id,
            "confirmed",
            expected_states=("applying",),
            clear_backup=True,
        )
        if not confirmed:
            raise RuntimeError("The fix lifecycle changed during confirmation.")
    except Exception:  # noqa: BLE001 - restore file and record rollback
        _cleanup_successor_children(start.successor_run_id)
        return _fail(
            start,
            reason="persistence_error",
            message=(
                "Persisting the re-verification result failed. "
                "The file change was rolled back."
            ),
            status_code=500,
            restore_file=True,
            file_changed=applied.changed,
        )

    run_state.set_latest_run_id(start.successor_run_id)
    run_state.set_verification_context(
        start.successor_run_id,
        VerificationContext(
            repository_path=str(start.repository_path),
            backend_path=(
                str(start.backend_path)
                if start.backend_path is not None
                else None
            ),
            documentation=start.documentation,
        ),
    )

    return ReverificationResult(
        successor_run_id=start.successor_run_id,
        origin_run_id=start.origin_run_id,
        target_contract_id=start.target_contract_id,
        outcome="confirmed",
        status_code=200,
        message=None,
        target_file=start.fix.target_file,
        file_changed=applied.changed,
        verified_contract=marked_verified,
        summary=fresh_result.summary,
        coverage=fresh_coverage,
        trust_score_before=start.trust_score_before,
        trust_score_after=trust_score_after,
    )


def _execute_safely(
    start: ReverificationStart,
) -> ReverificationResult:
    """Execute one re-verification, never leaving the fix ``applying``."""

    try:
        return execute_reverification(start)
    except Exception:  # noqa: BLE001 - always record a safe terminal state
        return _fail(
            start,
            reason="execution_error",
            message=(
                "Re-verification failed unexpectedly. "
                "The file change was rolled back."
            ),
            status_code=500,
            restore_file=True,
        )


def start_reverification(
    run_id: str,
    contract_id: str,
    *,
    executor: Executor | None = None,
) -> ReverificationLaunch:
    """Prepare and submit an asynchronous re-verification."""

    start = prepare_reverification(run_id, contract_id)
    active_executor = executor or get_executor()

    try:
        handle = active_executor.submit(
            lambda: _execute_safely(start)
        )
    except Exception as exc:
        _fail(
            start,
            reason="execution_error",
            message="Re-verification could not be started.",
            status_code=500,
            restore_file=False,
        )
        raise LifecycleError(
            "execution_error",
            "Re-verification could not be started.",
            status_code=500,
        ) from exc

    return ReverificationLaunch(
        successor_run_id=start.successor_run_id,
        origin_run_id=start.origin_run_id,
        target_contract_id=start.target_contract_id,
        handle=handle,
    )


def reverify_synchronously(
    run_id: str,
    contract_id: str,
) -> ReverificationResult:
    """Run one re-verification inline for the legacy synchronous route."""

    start = prepare_reverification(run_id, contract_id)
    return _execute_safely(start)


def recover_interrupted_fixes() -> int:
    """Recover fixes left in ``applying`` by an interrupted process.

    A successor that finished as ``confirmed`` is the source of truth and only
    the origin fix is completed. Otherwise the backup is restored when present
    and both the fix and any running successor are marked ``rolled_back``.
    """

    history_db.init_db()
    recovered = 0

    for run_id, contract_id in history_db.list_fix_states("applying"):
        record = history_db.get_run_record(run_id)
        fix = history_db.get_fix(run_id, contract_id)
        successor = history_db.find_reverification_successor(
            run_id,
            contract_id,
        )

        if (
            successor is not None
            and successor.status == "completed"
            and successor.reverification_outcome == "confirmed"
        ):
            history_db.set_fix_lifecycle(
                run_id,
                contract_id,
                "confirmed",
                expected_states=("applying",),
                clear_backup=True,
            )
            recovered += 1
            continue

        backup = history_db.get_fix_backup(run_id, contract_id)

        restore_failed = False
        if record is not None and fix is not None and backup is not None:
            try:
                target = resolve_target(
                    record.repository_path,
                    fix.target_file,
                )
                target.write_bytes(backup.encode("utf-8"))
            except (FixApplicationError, OSError):
                restore_failed = True

        if successor is not None and successor.status == "running":
            failed = successor.model_copy(
                update={
                    "status": "failed",
                    "error": _SAFE_FAILURE_ERROR,
                    "summary": None,
                    "trust_score": None,
                    "coverage": None,
                    "finished_at": datetime.now(timezone.utc),
                    "reverification_outcome": (
                        "rollback_failed"
                        if restore_failed
                        else "rolled_back"
                    ),
                    "reverification_reason": (
                        "interrupted_restore_failed"
                        if restore_failed
                        else "interrupted"
                    ),
                }
            )
            try:
                history_db.save_run_record(
                    failed,
                    run_type="reverify",
                )
            except Exception:  # noqa: BLE001 - best effort recovery
                pass

        if restore_failed:
            history_db.set_fix_lifecycle(
                run_id,
                contract_id,
                "applying",
                expected_states=("applying",),
                reason="interrupted_restore_failed",
                clear_backup=False,
            )
            continue

        history_db.set_fix_lifecycle(
            run_id,
            contract_id,
            "rolled_back",
            expected_states=("applying",),
            reason="interrupted",
            clear_backup=True,
        )
        recovered += 1

    return recovered
