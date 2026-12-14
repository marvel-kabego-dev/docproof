"""Tests for versioned, run-scoped SQLite history storage (roadmap A2)."""
from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.core.models import (
    DocumentationContract,
    FixSuggestion,
    RunRecord,
    VerificationSummary,
)
from app.storage import history_db
from app.verification.coverage import build_coverage

_FIXTURE_V0 = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "history_schema_v0.db"
)

_FIXTURE_V2 = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "history_schema_v2.db"
)

_CREATED = datetime(2026, 2, 1, 10, 0, 0, tzinfo=timezone.utc)
_FINISHED = _CREATED + timedelta(seconds=5)


def _database_path() -> Path:
    return Path(os.environ["DOCPROOF_HISTORY_DB"])


def _contract(
    contract_id: str = "C-1",
    *,
    status: str = "fail",
    claim: str = "Run the tests with pytest.",
) -> DocumentationContract:
    return DocumentationContract(
        id=contract_id,
        area="commands",
        source="README.md#L10",
        claim=claim,
        expected="pytest",
        actual="npm test",
        status=status,
        evidence="README.md:10",
        evidenceFile="README.md",
        evidenceLines="Line 10",
        evidenceSnippet="Run the tests with pytest.",
        suggested_fix="Run the tests with pytest.",
        approvalStatus="pending",
        approved=False,
        reverified=False,
        severity="medium",
    )


def _run_record(
    run_id: str = "run-a",
    *,
    repository_path: str = "/home/tester/project",
) -> tuple[RunRecord, list[DocumentationContract]]:
    contracts = [_contract()]
    coverage = build_coverage(contracts, documentation=["README.md"])

    record = RunRecord(
        run_id=run_id,
        repository_path=repository_path,
        repository_label="ignored",
        commit_revision="deadbeef",
        documentation=["README.md"],
        documentation_scope="selected",
        status="completed",
        summary=VerificationSummary(
            total=1,
            passed=0,
            failed=1,
            warnings=0,
        ),
        trust_score=0.0,
        coverage=coverage,
        created_at=_CREATED,
        finished_at=_FINISHED,
    )

    return record, contracts


def _fix(
    contract_id: str = "C-1",
    *,
    description: str = "Update the command.",
) -> FixSuggestion:
    return FixSuggestion(
        contract_id=contract_id,
        area="commands",
        patch_type="doc_edit",
        target_file="README.md",
        description=description,
        diff="",
        raw_fix=description,
    )


def _table_names(database_path: Path) -> set[str]:
    with sqlite3.connect(database_path) as connection:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }


def test_fresh_database_is_versioned_with_run_scoped_tables():
    assert not _database_path().exists()

    history_db.init_db()

    assert _table_names(_database_path()) >= {
        "runs",
        "contracts",
        "fixes",
    }
    # A fresh database is created directly at the current version; the old
    # history table is not recreated.
    assert "history_runs" not in _table_names(_database_path())

    with sqlite3.connect(_database_path()) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]

    assert version == history_db.SCHEMA_VERSION


def test_run_record_and_contracts_round_trip():
    record, contracts = _run_record()

    history_db.save_run_record(record)
    history_db.save_contracts(record.run_id, contracts)

    loaded = history_db.get_run_record(record.run_id)

    assert loaded is not None
    assert loaded.model_dump() == record.model_dump()
    assert loaded.repository_path == record.repository_path
    assert loaded.to_public_dict()["repository_label"] == "project"
    assert history_db.get_contracts(record.run_id) == contracts


def test_failed_run_preserves_status_and_error():
    record = RunRecord(
        run_id="run-failed",
        repository_path="/home/tester/broken",
        repository_label="broken",
        status="failed",
        error="The repository could not be scanned.",
        created_at=_CREATED,
        finished_at=_FINISHED,
    )

    history_db.save_run_record(record)

    loaded = history_db.get_run_record(record.run_id)

    assert loaded is not None
    assert loaded.status == "failed"
    assert loaded.error == "The repository could not be scanned."
    assert loaded.summary is None
    assert loaded.coverage is None


def test_failed_run_with_partial_results_is_not_in_legacy_history():
    record, _ = _run_record("run-failed-with-partial-results")
    failed_record = RunRecord(
        **{
            **record.model_dump(),
            "status": "failed",
            "error": "Verification stopped after partial results.",
        }
    )

    history_db.save_run_record(
        failed_record,
        branch="main",
        run_type="verify",
    )

    assert history_db.get_history() == []


def test_public_history_uses_redacted_repository_label():
    repository_path = r"C:\Users\Alice\private\project"
    record, _ = _run_record(
        "run-redacted-history",
        repository_path=repository_path,
    )
    history_db.save_run_record(
        record,
        branch="main",
        run_type="verify",
    )

    history = history_db.get_history(repository=repository_path)

    assert len(history) == 1
    assert history[0]["repository"] == "project"
    assert "Alice" not in history[0]["repository"]


def test_legacy_save_result_uses_redacted_repository_label():
    repository_path = r"C:\Users\Alice\private\project"

    saved = history_db.save_history_run(
        repository=repository_path,
        branch="main",
        run_type="verify",
        trust_score=100.0,
        summary={
            "total": 1,
            "passed": 1,
            "failed": 0,
            "warnings": 0,
        },
    )

    assert saved["repository"] == "project"
    assert "Alice" not in saved["repository"]


@pytest.mark.parametrize(
    "column",
    ["documentation", "summary", "coverage"],
)
def test_run_record_read_rejects_malformed_persisted_json(column: str):
    record, _ = _run_record(f"run-corrupt-{column}")
    history_db.save_run_record(record)

    with sqlite3.connect(_database_path()) as connection:
        connection.execute(
            f"UPDATE runs SET {column} = ? WHERE run_id = ?",
            ("{", record.run_id),
        )

    with pytest.raises(ValueError, match="Malformed JSON"):
        history_db.get_run_record(record.run_id)


def test_history_read_rejects_malformed_summary_json():
    record, _ = _run_record("run-corrupt-history-summary")
    history_db.save_run_record(record, branch="main", run_type="verify")

    with sqlite3.connect(_database_path()) as connection:
        connection.execute(
            "UPDATE runs SET summary = ? WHERE run_id = ?",
            ("{", record.run_id),
        )

    with pytest.raises(ValueError, match="Malformed JSON"):
        history_db.get_history()


def test_updating_a_run_keeps_its_child_rows():
    record, contracts = _run_record()

    pending = record.model_copy(
        update={
            "status": "pending",
            "summary": None,
            "trust_score": None,
            "coverage": None,
            "finished_at": None,
        }
    )

    history_db.save_run_record(pending)
    history_db.save_contracts(record.run_id, contracts)
    history_db.save_fixes(record.run_id, [_fix()])

    history_db.save_run_record(
        record,
        branch="main",
        run_type="verify",
    )

    loaded = history_db.get_run_record(record.run_id)

    assert loaded is not None
    assert loaded.status == "completed"
    assert loaded.summary == record.summary
    assert loaded.coverage == record.coverage
    assert history_db.get_contracts(record.run_id) == contracts
    assert len(history_db.get_fixes(record.run_id)) == 1


def test_contracts_are_isolated_by_run_id():
    run_a, contracts_a = _run_record("run-a", repository_path="/home/a")
    run_b, contracts_b = _run_record("run-b", repository_path="/home/b")

    contract_b = contracts_b[0].model_copy(
        update={
            "claim": "Run the tests with npm.",
            "status": "pass",
            "approvalStatus": "approved",
            "approved": True,
        }
    )

    history_db.save_run_record(run_a)
    history_db.save_run_record(run_b)
    history_db.save_contracts("run-a", contracts_a)
    history_db.save_contracts("run-b", [contract_b])

    run_a_contract = history_db.get_contract("run-a", "C-1")
    run_b_contract = history_db.get_contract("run-b", "C-1")

    assert run_a_contract is not None
    assert run_b_contract is not None
    assert run_a_contract.claim == "Run the tests with pytest."
    assert run_a_contract.status == "fail"
    assert run_b_contract.claim == "Run the tests with npm."
    assert run_b_contract.status == "pass"
    assert run_b_contract.approved is True
    assert history_db.get_contract("run-a", "missing") is None


def test_contract_approval_decision_is_stored():
    record, contracts = _run_record()
    history_db.save_run_record(record)
    history_db.save_contracts(record.run_id, contracts)

    assert history_db.set_contract_approval(record.run_id, "C-1", "rejected")
    assert not history_db.set_contract_approval(record.run_id, "missing", "approved")

    updated = history_db.get_contract(record.run_id, "C-1")

    assert updated is not None
    assert updated.approvalStatus == "rejected"
    assert updated.approved is False

    with pytest.raises(ValueError, match="status must be"):
        history_db.set_contract_approval(record.run_id, "C-1", "maybe")


def test_fix_approval_state_is_run_scoped():
    run_a, _ = _run_record("run-a", repository_path="/home/a")
    run_b, _ = _run_record("run-b", repository_path="/home/b")

    history_db.save_run_record(run_a)
    history_db.save_run_record(run_b)
    history_db.save_fixes("run-a", [_fix(description="Fix A.")])
    history_db.save_fixes("run-b", [_fix(description="Fix B.")])

    assert history_db.get_fix("run-a", "C-1").description == "Fix A."
    assert history_db.get_fix("run-b", "C-1").description == "Fix B."

    assert history_db.set_fix_approval("run-a", "C-1", "approved")
    assert history_db.get_fix_approval("run-a", "C-1") == "approved"
    assert history_db.get_fix_approval("run-b", "C-1") == "pending"

    assert history_db.set_fix_approval("run-b", "C-1", "rejected")
    assert history_db.get_fix_approval("run-b", "C-1") == "rejected"
    assert not history_db.set_fix_approval("run-b", "missing", "approved")

    with pytest.raises(ValueError, match="status must be"):
        history_db.set_fix_approval("run-a", "C-1", "maybe")


def test_regenerating_fixes_preserves_existing_decisions():
    record, _ = _run_record()
    history_db.save_run_record(record)
    history_db.save_fixes(record.run_id, [_fix(description="First wording.")])
    history_db.set_fix_approval(record.run_id, "C-1", "approved")

    history_db.save_fixes(record.run_id, [_fix(description="Second wording.")])

    assert history_db.get_fix(record.run_id, "C-1").description == "Second wording."
    assert history_db.get_fix_approval(record.run_id, "C-1") == "approved"


def test_unknown_run_id_is_rejected_for_child_rows():
    with pytest.raises(ValueError, match="unknown run_id"):
        history_db.save_contracts("missing", [_contract()])

    with pytest.raises(ValueError, match="unknown run_id"):
        history_db.save_fixes("missing", [_fix()])


def test_deleting_a_run_cascades_to_contracts_and_fixes():
    record, contracts = _run_record()
    history_db.save_run_record(record)
    history_db.save_contracts(record.run_id, contracts)
    history_db.save_fixes(record.run_id, [_fix()])

    history_db.delete_history_run(record.run_id)

    assert history_db.get_run_record(record.run_id) is None
    assert history_db.get_contracts(record.run_id) == []
    assert history_db.get_fixes(record.run_id) == []


def test_version_zero_database_upgrades_and_preserves_history():
    database_path = _database_path()
    shutil.copyfile(_FIXTURE_V0, database_path)

    history_db.init_db()

    with sqlite3.connect(database_path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        legacy_count = connection.execute(
            "SELECT COUNT(*) FROM history_runs"
        ).fetchone()[0]

    assert version == history_db.SCHEMA_VERSION
    assert legacy_count == 2  # migration does not delete original rows
    assert _table_names(database_path) >= {"runs", "contracts", "fixes"}

    history = history_db.get_history()

    assert [run["id"] for run in history] == [
        "run-legacy-002",
        "run-legacy-001",
    ]

    newest, oldest = history

    assert newest["runType"] == "reverify"
    assert newest["branch"] == "release"
    assert newest["commit"] == "local"
    assert newest["summary"] == {
        "total": 1,
        "passed": 1,
        "failed": 0,
        "warnings": 0,
    }

    assert oldest["runType"] == "verify"
    assert oldest["repository"] == "legacy-project"
    assert oldest["commit"] == "abc123def456"
    assert oldest["trustScore"] == 62.5
    assert oldest["summary"] == {
        "total": 8,
        "passed": 5,
        "failed": 2,
        "warnings": 1,
    }

    migrated = history_db.get_run_record("run-legacy-001")
    migrated_local = history_db.get_run_record("run-legacy-002")

    assert migrated is not None
    assert migrated_local is not None
    assert migrated.status == "completed"
    assert migrated.repository_path == (
        "C:/Users/Legacy/workspaces/legacy-project"
    )
    assert migrated.repository_label == "legacy-project"
    assert migrated.commit_revision == "abc123def456"
    assert migrated.summary == VerificationSummary(
        total=8,
        passed=5,
        failed=2,
        warnings=1,
    )
    assert migrated.trust_score == 62.5
    assert migrated.documentation == []
    assert migrated.documentation_scope == "unknown"
    assert migrated.coverage is None
    assert migrated_local.commit_revision is None
    assert migrated_local.documentation_scope == "unknown"


def test_version_one_migration_marks_unrecorded_scope_unknown():
    database_path = _database_path()
    created_at = _CREATED.isoformat()

    with sqlite3.connect(database_path) as connection:
        history_db._create_v1_tables(connection)
        for run_id, documentation, scope in (
            ("run-v1-unknown", "[]", "selected"),
            ("run-v1-known", '["README.md"]', "selected"),
        ):
            connection.execute(
                """
                INSERT INTO runs (
                    run_id,
                    repository_path,
                    repository_label,
                    documentation,
                    documentation_scope,
                    status,
                    summary,
                    trust_score,
                    created_at,
                    branch,
                    run_type
                )
                VALUES (?, ?, ?, ?, ?, 'completed',
                        '{"total":0,"passed":0,"failed":0,"warnings":0}',
                        0, ?, 'main', 'verify')
                """,
                (
                    run_id,
                    "/home/tester/project",
                    "project",
                    documentation,
                    scope,
                    created_at,
                ),
            )
        connection.execute("PRAGMA user_version = 1")

    history_db.init_db()

    with sqlite3.connect(database_path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]

    unknown = history_db.get_run_record("run-v1-unknown")
    known = history_db.get_run_record("run-v1-known")

    assert version == history_db.SCHEMA_VERSION
    assert unknown is not None
    assert unknown.documentation_scope == "unknown"
    assert known is not None
    assert known.documentation_scope == "selected"
    assert known.documentation == ["README.md"]


def test_version_two_fixture_migrates_preserving_runs_contracts_fixes_and_approvals():
    database_path = _database_path()
    shutil.copyfile(_FIXTURE_V2, database_path)

    history_db.init_db()
    history_db.init_db()

    with sqlite3.connect(database_path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        run_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(runs)")
        }
        fix_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(fixes)")
        }

    assert version == 3
    assert {
        "origin_run_id",
        "target_contract_id",
        "reverification_outcome",
        "reverification_reason",
    } <= run_columns
    assert {
        "lifecycle_state",
        "lifecycle_reason",
        "target_file_hash",
        "backup_content",
    } <= fix_columns

    record = history_db.get_run_record("run-v2-fixture")
    assert record is not None
    assert record.status == "completed"
    assert record.trust_score == 50.0
    assert record.origin_run_id is None
    assert record.target_contract_id is None
    assert record.reverification_outcome is None

    contracts = history_db.get_contracts("run-v2-fixture")
    assert [contract.id for contract in contracts] == [
        "C-APPROVED",
        "C-PENDING",
    ]
    by_id = {contract.id: contract for contract in contracts}
    assert by_id["C-APPROVED"].approvalStatus == "approved"
    assert by_id["C-APPROVED"].approved is True
    assert by_id["C-PENDING"].approvalStatus == "pending"

    approved_state = history_db.get_fix_state("run-v2-fixture", "C-APPROVED")
    pending_state = history_db.get_fix_state("run-v2-fixture", "C-PENDING")
    assert approved_state is not None
    assert approved_state.approval_status == "approved"
    assert approved_state.lifecycle_state == "approved"
    assert approved_state.target_file_hash is None
    assert pending_state is not None
    assert pending_state.approval_status == "pending"
    assert pending_state.lifecycle_state == "proposed"
    assert pending_state.target_file_hash is None

    fixes = history_db.get_fixes("run-v2-fixture")
    assert [fix.contract_id for fix in fixes] == ["C-APPROVED", "C-PENDING"]


def test_migrated_database_accepts_new_run_scoped_data():
    database_path = _database_path()
    shutil.copyfile(_FIXTURE_V0, database_path)
    history_db.init_db()

    record, contracts = _run_record("run-new", repository_path="/home/new")
    history_db.save_run_record(record, branch="main", run_type="verify")
    history_db.save_contracts(record.run_id, contracts)
    history_db.save_fixes(record.run_id, [_fix()])

    assert history_db.get_run_record("run-new") == record
    assert history_db.get_contracts("run-new") == contracts
    assert len(history_db.get_fixes("run-new")) == 1

    history = history_db.get_history()

    assert history[0]["id"] == "run-new"
    assert len(history) == 3
