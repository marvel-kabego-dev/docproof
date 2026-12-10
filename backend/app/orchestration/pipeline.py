"""Full Pipeline Orchestration.

Chains the verification subagents and the fix generator into a single
end-to-end execution flow:

  1. Runtime   — version claims in docs vs. package.json / setup.cfg / .nvmrc
  2. Commands  — shell commands in docs vs. scripts defined in package.json
  3. Config    — env-var declarations in .env.example vs. docs and source code
  4. API Docs  — HTTP endpoints in docs vs. FastAPI route implementations
  5. Fix       — generates a FixSuggestion for every failing contract

The pipeline is intentionally read-only: it never approves a fix, never writes
to the repository, and never claims that a suggestion has been verified.  Real
re-verification happens only after a human approves a stored fix and the API
re-verification endpoint applies it and checks the changed files.

The public entry point is ``run()``, which returns a ``PipelineResult``
containing the initial verification report.

Public API
----------
run(
    repo_path:    str | Path,
    backend_path: str | Path | None = None,
    documentation: list[str] | None = None,
) -> PipelineResult
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import List, Literal, Optional

from pydantic import BaseModel

from app.core.models import (
    DocumentationContract,
    FixSuggestion,
    VerificationCoverage,
    VerificationSummary,
)
from app.orchestration.subagents import (
    api_docs_agent,
    commands_agent,
    config_env_agent,
    fix_agent,
    runtime_agent,
)
from app.orchestration.subagents.reverification_agent import ReverificationResult
from app.verification.coverage import build_coverage
from app.verification.documentation_sources import resolve_documentation_paths
from app.verification.trust_score import calculate_trust_score


# ---------------------------------------------------------------------------
# Output schema
# ---------------------------------------------------------------------------

class PipelineResult(BaseModel):
    """Aggregated, JSON-serialisable report produced by the full pipeline.

    Attributes
    ----------
    contracts:
        All ``DocumentationContract`` objects produced by the four verification
        agents (runtime, commands, config_env, api_docs).
    fixes:
        One ``FixSuggestion`` per failing contract (empty when all pass).
    reverification:
        Always ``None`` for an initial pipeline run.  Re-verification is a
        separate, human-approved operation that applies a fix and scans the
        changed repository; its result cannot be known here.
    summary:
        Aggregate pass / fail / warning counts across *all* contracts from
        the initial verification run.
    trust_score:
        Documentation trust score (0.0–100.0) computed from the *initial*
        verification results.
    trust_score_after:
        Always ``None`` for an initial pipeline run.  A post-fix score is only
        available after a real re-verification completes.
    coverage:
        The selected documentation scope plus per-area counts of the checks
        that were actually generated. Empty areas are reported as having no
        checkable results, never as a pass.
    elapsed_seconds:
        Wall-clock time taken by the pipeline run (float, rounded to 3 dp).
    """

    contracts: List[DocumentationContract]
    fixes: List[FixSuggestion]
    reverification: Optional[ReverificationResult] = None
    summary: VerificationSummary
    trust_score: float
    trust_score_after: Optional[float] = None
    elapsed_seconds: float
    coverage: Optional[VerificationCoverage] = None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _run_verification_agents(
    repo_path: Path,
    backend_path: Optional[Path],
    documentation_paths: list[Path] | None = None,
) -> list[DocumentationContract]:
    """Invoke all four verification agents and merge their contract lists.

    Order: runtime → commands → config_env → api_docs.
    """
    contracts: list[DocumentationContract] = []
    if documentation_paths is None:
        contracts.extend(runtime_agent.run(repo_path))
        contracts.extend(commands_agent.run(repo_path))
        contracts.extend(config_env_agent.run(repo_path))
    else:
        contracts.extend(
            runtime_agent.run(repo_path, documentation_paths)
        )
        contracts.extend(
            commands_agent.run(repo_path, documentation_paths)
        )
        contracts.extend(
            config_env_agent.run(repo_path, documentation_paths)
        )
    if backend_path is not None:
        if documentation_paths is None:
            contracts.extend(
                api_docs_agent.run(repo_path, backend_path=backend_path)
            )
        else:
            contracts.extend(
                api_docs_agent.run(
                    repo_path,
                    backend_path=backend_path,
                    documentation_paths=documentation_paths,
                )
            )
    else:
        if documentation_paths is None:
            contracts.extend(api_docs_agent.run(repo_path))
        else:
            contracts.extend(
                api_docs_agent.run(
                    repo_path,
                    documentation_paths=documentation_paths,
                )
            )
    return contracts


def _build_summary(contracts: list[DocumentationContract]) -> VerificationSummary:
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
# Public entry point
# ---------------------------------------------------------------------------

def run(
    repo_path: str | Path,
    backend_path: str | Path | None = None,
    documentation: list[str] | None = None,
) -> PipelineResult:
    """Execute the full verification pipeline against *repo_path*.

    Pipeline stages
    ---------------
    1. Runtime agent  — version claims vs. configuration files
    2. Commands agent — shell commands vs. package.json scripts
    3. Config agent   — env var declarations vs. docs and source
    4. API docs agent — documented endpoints vs. FastAPI routes
    5. Fix agent      — generates a fix for each failing contract

    The run is read-only.  Fixes are suggestions only; nothing is approved,
    applied, or marked as reverified.

    Parameters
    ----------
    repo_path:
        Absolute or relative path to the repository root to analyse.
    backend_path:
        Directory containing the FastAPI application source.  When ``None``
        the api_docs_agent defaults to ``<repo_path>/../backend``, which
        matches the project layout.
    documentation:
        Repository-relative documentation paths to scan for claims.  When
        ``None``, each agent uses its existing default discovery behavior.

    Returns
    -------
    PipelineResult
        A fully populated, JSON-serialisable report.
    """
    t0 = time.perf_counter()

    repo = Path(repo_path).resolve()
    backend: Optional[Path] = Path(backend_path).resolve() if backend_path is not None else None

    # ------------------------------------------------------------------
    # Stage 1–4: verification agents
    # ------------------------------------------------------------------
    documentation_paths = resolve_documentation_paths(repo, documentation)

    if documentation_paths is None:
        coverage_documentation: list[str] = []
        coverage_scope: Literal["selected", "repository_default"] = (
            "repository_default"
        )
    else:
        coverage_documentation = [
            path.relative_to(repo).as_posix()
            for path in documentation_paths
        ]
        coverage_scope = "selected"

    contracts = _run_verification_agents(repo, backend, documentation_paths)

    # ------------------------------------------------------------------
    # Stage 5: fix agent (processes only failing contracts)
    #
    # Fixes are suggestions.  They are NOT approved or applied here.
    # ------------------------------------------------------------------
    fixes = fix_agent.run(contracts)

    # ------------------------------------------------------------------
    # Aggregate
    # ------------------------------------------------------------------
    summary = _build_summary(contracts)
    trust_score = calculate_trust_score(contracts)
    coverage = build_coverage(
        contracts,
        documentation=coverage_documentation,
        scope=coverage_scope,
    )
    elapsed = round(time.perf_counter() - t0, 3)

    # Post-fix state is only known after a human-approved fix is applied and
    # the changed repository is verified by the re-verification endpoint.
    return PipelineResult(
        contracts=contracts,
        fixes=fixes,
        reverification=None,
        summary=summary,
        trust_score=trust_score,
        trust_score_after=None,
        coverage=coverage,
        elapsed_seconds=elapsed,
    )


def run_and_dump(
    repo_path: str | Path,
    backend_path: str | Path | None = None,
    *,
    documentation: list[str] | None = None,
    indent: int = 2,
) -> str:
    """Run the pipeline and return the result as a formatted JSON string.

    Convenience wrapper around ``run()`` for CLI and integration use.

    Parameters
    ----------
    repo_path, backend_path, documentation:
        Forwarded to ``run()``.
    indent:
        JSON indentation level (default 2).

    Returns
    -------
    str
        Pretty-printed JSON representation of a ``PipelineResult``.
    """
    result = run(
        repo_path,
        backend_path=backend_path,
        documentation=documentation,
    )
    return json.dumps(result.model_dump(), indent=indent)
