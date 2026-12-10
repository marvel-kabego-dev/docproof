"""Read-only repository re-scan helpers.

This module used to apply approved fixes in memory and merge an optimistic
``reverified=True`` state into a fresh scan.  That behaviour fabricated
verification: a suggested fix could be reported as passed without ever being
written to disk or checked against the resulting files.

The module now exposes only a read-only scan.  Actual re-verification lives in
``app.api.reverify`` and follows the authoritative lifecycle:

    approved fix -> safe file patch -> fresh scan -> persist on success

Nothing here approves contracts, applies patches, or sets ``reverified``.

Public API
----------
run(
    repo_path:    str | Path,
    backend_path: str | Path | None = None,
) -> list[DocumentationContract]
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel

from app.core.models import (
    DocumentationContract,
    VerificationSummary,
)
import app.orchestration.subagents.api_docs_agent as api_docs_agent
import app.orchestration.subagents.commands_agent as commands_agent
import app.orchestration.subagents.config_env_agent as config_env_agent
import app.orchestration.subagents.runtime_agent as runtime_agent


# ---------------------------------------------------------------------------
# Output schema
# ---------------------------------------------------------------------------

class ReverificationResult(BaseModel):
    """Shape of a completed re-verification result.

    An initial pipeline run never produces this object; its
    ``PipelineResult.reverification`` field is ``None`` until a human-approved
    fix has actually been applied and re-scanned by the API endpoint.
    """

    contracts: List[DocumentationContract]
    summary: VerificationSummary
    all_pass: bool
    applied_fix_count: int
    stub_count: int


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def _build_summary(
    contracts: list[DocumentationContract],
) -> VerificationSummary:
    """Count pass / fail / warning contracts."""

    passed = sum(1 for c in contracts if c.status == "pass")
    failed = sum(1 for c in contracts if c.status == "fail")
    warnings = sum(1 for c in contracts if c.status == "warning")

    return VerificationSummary(
        total=len(contracts),
        passed=passed,
        failed=failed,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Read-only scan
# ---------------------------------------------------------------------------

def run(
    repo_path: str | Path,
    backend_path: str | Path | None = None,
) -> list[DocumentationContract]:
    """Re-run every verification agent against the current repository files.

    This is a pure read: it never writes a file, never applies a fix, and never
    changes approval or re-verification state.  Fresh contracts therefore keep
    ``approved=False`` and ``reverified=False`` until the re-verification
    endpoint persists an authoritative result.
    """

    repo = Path(repo_path).resolve()
    backend: Optional[Path] = (
        Path(backend_path).resolve()
        if backend_path is not None
        else None
    )

    contracts: List[DocumentationContract] = []
    contracts.extend(runtime_agent.run(repo))
    contracts.extend(commands_agent.run(repo))
    contracts.extend(config_env_agent.run(repo))

    if backend is not None:
        contracts.extend(api_docs_agent.run(repo, backend_path=backend))
    else:
        contracts.extend(api_docs_agent.run(repo))

    return contracts
