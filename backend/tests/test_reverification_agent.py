"""Tests for the read-only re-verification scan helper.

The old reverification agent applied fixes in memory and merged an optimistic
``reverified=True`` state into a fresh scan.  These tests lock in the corrected
contract: the helper only re-scans repository files and never approves, applies,
or marks anything as verified.
"""
from __future__ import annotations

from pathlib import Path

from app.core.models import DocumentationContract, VerificationSummary
from app.orchestration.subagents.reverification_agent import (
    _build_summary,
    run,
)


# ---------------------------------------------------------------------------
# Locate the canonical sample_repo relative to this test file.
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_REPO = _REPO_ROOT / "sample_repo"
BACKEND_DIR = _REPO_ROOT / "backend"


# ---------------------------------------------------------------------------
# _build_summary — pure helper
# ---------------------------------------------------------------------------

def _make_contract(
    *,
    id: str = "TEST-001",
    area: str = "runtime_requirements",
    source: str = "README.md#L10",
    claim: str = "Requires Node.js 18+",
    expected: str = "Node.js >=18",
    actual: str = "Node.js >=20",
    status: str = "fail",
    evidence: str = "Mismatch detected.",
    suggested_fix: str = "Update the docs.",
    approved: bool = False,
    reverified: bool = False,
    approval_status: str = "pending",
) -> DocumentationContract:
    return DocumentationContract(
        id=id,
        area=area,  # type: ignore[arg-type]
        source=source,
        claim=claim,
        expected=expected,
        actual=actual,
        status=status,  # type: ignore[arg-type]
        evidence=evidence,
        suggested_fix=suggested_fix,
        approvalStatus=approval_status,  # type: ignore[arg-type]
        approved=approved,
        reverified=reverified,
    )


class TestBuildSummary:
    def test_empty_list(self):
        s = _build_summary([])
        assert s.total == 0
        assert s.passed == 0
        assert s.failed == 0
        assert s.warnings == 0

    def test_all_pass(self):
        contracts = [
            _make_contract(id=f"C-{i}", status="pass")
            for i in range(3)
        ]
        s = _build_summary(contracts)
        assert s.total == 3
        assert s.passed == 3
        assert s.failed == 0
        assert s.warnings == 0

    def test_mixed_statuses(self):
        contracts = [
            _make_contract(id="C-1", status="pass"),
            _make_contract(id="C-2", status="fail"),
            _make_contract(id="C-3", status="warning"),
            _make_contract(id="C-4", status="pass"),
        ]
        s = _build_summary(contracts)
        assert s.total == 4
        assert s.passed == 2
        assert s.failed == 1
        assert s.warnings == 1

    def test_returns_verification_summary_type(self):
        assert isinstance(_build_summary([]), VerificationSummary)


# ---------------------------------------------------------------------------
# run() — read-only scan
# ---------------------------------------------------------------------------

class TestRunReadOnlyScan:
    def test_empty_repo_returns_empty_list(self, tmp_path):
        assert run(tmp_path) == []

    def test_sample_repo_returns_contracts(self):
        contracts = run(SAMPLE_REPO, backend_path=BACKEND_DIR)
        assert len(contracts) > 0
        assert all(isinstance(c, DocumentationContract) for c in contracts)

    def test_sample_repo_covers_all_areas(self):
        contracts = run(SAMPLE_REPO, backend_path=BACKEND_DIR)
        assert {c.area for c in contracts} == {
            "runtime_requirements",
            "commands",
            "config_env",
            "api_docs",
        }

    def test_scan_never_approves_contracts(self):
        contracts = run(SAMPLE_REPO, backend_path=BACKEND_DIR)
        for contract in contracts:
            assert contract.approved is False
            assert contract.approvalStatus == "pending"

    def test_scan_never_marks_contracts_reverified(self):
        contracts = run(SAMPLE_REPO, backend_path=BACKEND_DIR)
        for contract in contracts:
            assert contract.reverified is False

    def test_scan_does_not_write_to_repository(self, tmp_path):
        readme = tmp_path / "README.md"
        original = "Requires Node.js 18+\n"
        readme.write_text(original, encoding="utf-8")

        run(tmp_path)

        assert readme.read_text(encoding="utf-8") == original

    def test_scan_ignores_previous_approval_state(self, tmp_path):
        """A fresh scan cannot inherit approval state from a caller's models."""
        readme = tmp_path / "README.md"
        readme.write_text("Requires Node.js 18+\n", encoding="utf-8")

        contracts = run(tmp_path)

        assert all(c.approved is False for c in contracts)
        assert all(c.reverified is False for c in contracts)
