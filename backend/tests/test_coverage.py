"""Unit tests for coverage metadata derived from generated contracts."""
from __future__ import annotations

from app.core.models import DocumentationContract, VerificationArea
from app.verification.coverage import VERIFICATION_AREAS, build_coverage


def _make_contract(
    contract_id: str,
    area: VerificationArea,
    status: str,
) -> DocumentationContract:
    return DocumentationContract(
        id=contract_id,
        area=area,
        source="README.md#L1",
        claim="generated claim",
        expected="expected",
        actual="actual",
        status=status,
        evidence="evidence",
        suggested_fix="",
        approvalStatus="pending",
        approved=False,
        reverified=False,
    )


def test_coverage_lists_selected_documentation_and_all_supported_areas():
    coverage = build_coverage(
        [
            _make_contract("C-1", "commands", "pass"),
        ],
        documentation=["README.md", "docs/api.md"],
        scope="selected",
    )

    assert coverage.documentation == ["README.md", "docs/api.md"]
    assert coverage.documentation_scope == "selected"
    assert [category.area for category in coverage.categories] == list(VERIFICATION_AREAS)
    assert coverage.generated_results == 1


def test_coverage_counts_generated_results_by_area():
    coverage = build_coverage(
        [
            _make_contract("C-1", "runtime_requirements", "pass"),
            _make_contract("C-2", "runtime_requirements", "fail"),
            _make_contract("C-3", "config_env", "warning"),
        ],
        documentation=["README.md"],
    )

    by_area = {category.area: category for category in coverage.categories}

    assert by_area["runtime_requirements"].generated_results == 2
    assert by_area["runtime_requirements"].passed == 1
    assert by_area["runtime_requirements"].failed == 1
    assert by_area["runtime_requirements"].outcome == "issues_found"

    assert by_area["config_env"].generated_results == 1
    assert by_area["config_env"].warnings == 1
    assert by_area["config_env"].outcome == "issues_found"

    assert coverage.generated_results == 3


def test_empty_categories_are_no_checkable_results_not_passes():
    coverage = build_coverage([], documentation=["README.md"])

    assert coverage.generated_results == 0
    for category in coverage.categories:
        assert category.generated_results == 0
        assert category.passed == 0
        assert category.failed == 0
        assert category.warnings == 0
        assert category.outcome == "no_checkable_results"


def test_all_passing_generated_checks_report_passed_outcome():
    coverage = build_coverage(
        [
            _make_contract("C-1", "api_docs", "pass"),
            _make_contract("C-2", "api_docs", "pass"),
        ],
        documentation=["docs/api.md"],
    )

    api_docs = next(
        category
        for category in coverage.categories
        if category.area == "api_docs"
    )

    assert api_docs.generated_results == 2
    assert api_docs.outcome == "all_generated_checks_passed"


def test_repository_default_scope_is_explicit():
    coverage = build_coverage([], documentation=None, scope="repository_default")

    assert coverage.documentation == []
    assert coverage.documentation_scope == "repository_default"
