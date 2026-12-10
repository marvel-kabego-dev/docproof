"""Build coverage metadata for generated verification results.

DocProof runs deterministic, rule-based checks for four supported areas. The
coverage model describes the selected documentation scope and the checks that
were actually generated. It is deliberately *not* a census of every statement,
example, or code block in the documentation.
"""
from __future__ import annotations

from typing import Literal, Sequence

from app.core.models import (
    CoverageCategory,
    CoverageOutcome,
    DocumentationContract,
    VerificationArea,
    VerificationCoverage,
)

VERIFICATION_AREAS: tuple[VerificationArea, ...] = (
    "runtime_requirements",
    "commands",
    "config_env",
    "api_docs",
)


def build_coverage(
    contracts: Sequence[DocumentationContract],
    documentation: Sequence[str] | None = None,
    scope: Literal["selected", "repository_default"] = "selected",
) -> VerificationCoverage:
    """Summarise the generated contracts by supported verification area.

    Parameters
    ----------
    contracts:
        Contracts produced by the initial or re-verification pipeline.
    documentation:
        Repository-relative documentation paths included in the run. Empty for
        runs that used each scanner's default documentation discovery.
    scope:
        ``selected`` when the caller supplied documentation paths,
        ``repository_default`` when scanners discovered them themselves.
    """

    categories: list[CoverageCategory] = []

    for area in VERIFICATION_AREAS:
        area_contracts = [
            contract
            for contract in contracts
            if contract.area == area
        ]
        passed = sum(
            1 for contract in area_contracts
            if contract.status == "pass"
        )
        failed = sum(
            1 for contract in area_contracts
            if contract.status == "fail"
        )
        warnings = sum(
            1 for contract in area_contracts
            if contract.status == "warning"
        )
        generated_results = len(area_contracts)

        if generated_results == 0:
            outcome: CoverageOutcome = "no_checkable_results"
        elif failed == 0 and warnings == 0:
            outcome = "all_generated_checks_passed"
        else:
            outcome = "issues_found"

        categories.append(
            CoverageCategory(
                area=area,
                generated_results=generated_results,
                passed=passed,
                failed=failed,
                warnings=warnings,
                outcome=outcome,
            )
        )

    return VerificationCoverage(
        documentation=list(documentation or []),
        documentation_scope=scope,
        categories=categories,
        generated_results=len(contracts),
    )
