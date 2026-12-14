"""Helpers for building safe, run-scoped verification records."""
from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from app.core.labels import display_label_for_repository
from app.core.models import (
    DocumentationScope,
    ReverificationOutcome,
    RunRecord,
    RunStatus,
    VerificationCoverage,
    VerificationSummary,
)

_GIT_TIMEOUT_SECONDS = 2.0

__all__ = [
    "create_run_record",
    "display_label_for_repository",
    "read_commit_revision",
]


def read_commit_revision(
    repository_path: str | Path,
    *,
    timeout_seconds: float = _GIT_TIMEOUT_SECONDS,
) -> str | None:
    """Return the local checkout's ``HEAD`` revision, or ``None``.

    The lookup is read-only, uses an argument array rather than a shell, and
    fails closed when Git is missing, the directory is not a repository, or the
    command times out.
    """

    repository = Path(repository_path)

    if not repository.is_dir():
        return None

    try:
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(repository),
                "rev-parse",
                "--verify",
                "HEAD",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if completed.returncode != 0:
        return None

    revision = completed.stdout.strip().splitlines()
    if not revision:
        return None

    value = revision[0].strip()
    return value or None


def create_run_record(
    *,
    run_id: str,
    repository_path: str | Path,
    documentation: Sequence[str] | None = None,
    documentation_scope: DocumentationScope = "selected",
    status: RunStatus = "pending",
    error: str | None = None,
    summary: VerificationSummary | None = None,
    trust_score: float | None = None,
    coverage: VerificationCoverage | None = None,
    created_at: datetime | None = None,
    finished_at: datetime | None = None,
    origin_run_id: str | None = None,
    target_contract_id: str | None = None,
    reverification_outcome: ReverificationOutcome | None = None,
    reverification_reason: str | None = None,
) -> RunRecord:
    """Build a run record with a redacted label and captured Git revision."""

    try:
        resolved = Path(repository_path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        resolved = Path(repository_path)

    return RunRecord(
        run_id=run_id,
        repository_path=str(resolved),
        repository_label=display_label_for_repository(resolved),
        commit_revision=read_commit_revision(resolved),
        documentation=list(documentation or []),
        documentation_scope=documentation_scope,
        status=status,
        error=error,
        summary=summary,
        trust_score=trust_score,
        coverage=coverage,
        created_at=created_at or datetime.now(timezone.utc),
        finished_at=finished_at,
        origin_run_id=origin_run_id,
        target_contract_id=target_contract_id,
        reverification_outcome=reverification_outcome,
        reverification_reason=reverification_reason,
    )
