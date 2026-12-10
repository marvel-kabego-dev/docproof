"""Tests for the run-scoped verification record model."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.models import (
    DocumentationContract,
    RunRecord,
    VerificationSummary,
)
from app.core.run_record import (
    create_run_record,
    display_label_for_repository,
    read_commit_revision,
)
from app.verification.coverage import build_coverage

_CREATED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
_FINISHED = _CREATED + timedelta(seconds=12)


def _empty_coverage():
    return build_coverage([], documentation=["README.md"])


def _contract(contract_id: str, area: str, status: str):
    return DocumentationContract(
        id=contract_id,
        area=area,
        source="README.md",
        claim="Documented behavior.",
        expected="expected",
        actual="actual",
        status=status,
        evidence="README.md:1",
        suggested_fix="",
        approvalStatus="pending",
        approved=False,
        reverified=False,
    )


def _coverage_with_results():
    contracts = [
        _contract("c-pass", "runtime_requirements", "pass"),
        _contract("c-fail", "commands", "fail"),
        _contract("c-warn", "config_env", "warning"),
    ]

    return build_coverage(contracts, documentation=["README.md"])


def _completed(
    stdout: str = "",
    returncode: int = 0,
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["git"],
        returncode=returncode,
        stdout=stdout,
        stderr="",
    )


def test_run_record_serializes_complete_run_with_revision():
    record = RunRecord(
        run_id="run-001",
        repository_path="/home/alice/workspaces/project",
        repository_label="project",
        commit_revision="0123456789abcdef0123456789abcdef01234567",
        documentation=["README.md", "docs/setup.md"],
        documentation_scope="selected",
        status="completed",
        summary=VerificationSummary(
            total=3,
            passed=1,
            failed=1,
            warnings=1,
        ),
        trust_score=50.0,
        coverage=_coverage_with_results(),
        created_at=_CREATED,
        finished_at=_FINISHED,
    )

    dumped = record.model_dump(mode="json")

    assert dumped["run_id"] == "run-001"
    assert dumped["repository_label"] == "project"
    assert dumped["commit_revision"].startswith("012345")
    assert dumped["documentation"] == ["README.md", "docs/setup.md"]
    assert dumped["documentation_scope"] == "selected"
    assert dumped["status"] == "completed"
    assert dumped["summary"]["total"] == 3
    assert dumped["trust_score"] == 50.0
    assert dumped["coverage"]["generated_results"] == 3

    loaded = json.loads(record.model_dump_json())
    assert loaded["created_at"].startswith("2026-01-02T03:04:05")
    assert loaded["finished_at"].startswith("2026-01-02T03:04:17")


def test_run_record_serializes_empty_completed_run():
    record = RunRecord(
        run_id="run-empty",
        repository_path="/tmp/empty-project",
        repository_label="empty-project",
        status="completed",
        documentation=["README.md"],
        summary=VerificationSummary(
            total=0,
            passed=0,
            failed=0,
            warnings=0,
        ),
        trust_score=0.0,
        coverage=_empty_coverage(),
        created_at=_CREATED,
        finished_at=_FINISHED,
    )

    dumped = record.model_dump(mode="json")

    assert dumped["summary"] == {
        "total": 0,
        "passed": 0,
        "failed": 0,
        "warnings": 0,
    }
    assert dumped["trust_score"] == 0.0
    assert dumped["coverage"]["generated_results"] == 0
    assert all(
        category["outcome"] == "no_checkable_results"
        for category in dumped["coverage"]["categories"]
    )


def test_run_record_serializes_failed_run_without_results():
    record = RunRecord(
        run_id="run-failed",
        repository_path="/home/alice/private-project",
        repository_label="private-project",
        status="failed",
        error="The repository could not be scanned.",
        created_at=_CREATED,
        finished_at=_FINISHED,
    )

    dumped = record.model_dump(mode="json")

    assert dumped["status"] == "failed"
    assert dumped["error"] == "The repository could not be scanned."
    assert dumped["summary"] is None
    assert dumped["trust_score"] is None
    assert dumped["coverage"] is None
    assert dumped["commit_revision"] is None


def test_summary_and_coverage_totals_must_match():
    with pytest.raises(ValidationError, match="summary.total"):
        RunRecord(
            run_id="run-mismatch",
            repository_path="/tmp/project",
            repository_label="project",
            status="completed",
            summary=VerificationSummary(
                total=3,
                passed=1,
                failed=1,
                warnings=1,
            ),
            coverage=_empty_coverage(),
            created_at=_CREATED,
            finished_at=_FINISHED,
        )


def test_public_dict_excludes_posix_parent_path_and_redacts_bad_label():
    private_path = "/home/alice/private/workspaces/my-service"
    record = RunRecord(
        run_id="run-posix",
        repository_path=private_path,
        repository_label=private_path,
        status="completed",
        created_at=_CREATED,
        finished_at=_FINISHED,
    )

    public = record.to_public_dict()
    serialized = json.dumps(public)

    assert "repository_path" not in public
    assert public["repository_label"] == "my-service"
    assert record.repository_label == "my-service"
    assert "alice" not in serialized
    assert "/home" not in serialized


def test_public_dict_excludes_windows_parent_path_and_redacts_bad_label():
    private_path = r"C:\Users\Alice\private\workspaces\my-service"
    record = RunRecord(
        run_id="run-windows",
        repository_path=private_path,
        repository_label=private_path,
        status="completed",
        created_at=_CREATED,
        finished_at=_FINISHED,
    )

    public = record.to_public_dict()
    serialized = json.dumps(public)

    assert "repository_path" not in public
    assert public["repository_label"] == "my-service"
    assert record.repository_label == "my-service"
    assert "Alice" not in serialized
    assert "Users" not in serialized


def test_public_dict_replaces_error_details_with_path_safe_message():
    private_path = r"C:\Users\Alice\private\workspaces\my-service"
    record = RunRecord(
        run_id="run-error-path",
        repository_path=private_path,
        repository_label="my-service",
        status="failed",
        error=f"Failed to scan {private_path}",
        created_at=_CREATED,
    )

    public = record.to_public_dict()
    serialized = json.dumps(public)

    assert private_path not in serialized
    assert "Alice" not in serialized
    assert public["error"] == (
        "The verification run failed. Detailed error information is withheld "
        "from public output."
    )
    assert record.model_dump()["error"] == f"Failed to scan {private_path}"


@pytest.mark.parametrize(
    "path",
    [
        "/home/alice/private/README.md",
        r"C:\Users\Alice\private\README.md",
        "../private/README.md",
        "docs/../../private/README.md",
    ],
)
def test_run_record_rejects_unsafe_documentation_paths(path: str):
    with pytest.raises(ValidationError, match="repository-relative|traverse"):
        RunRecord(
            run_id="run-unsafe-doc",
            repository_path="/home/alice/project",
            repository_label="project",
            documentation=[path],
            created_at=_CREATED,
        )


def test_public_dict_revalidates_mutated_documentation_paths():
    record = RunRecord(
        run_id="run-mutated-doc",
        repository_path="/home/alice/project",
        repository_label="project",
        documentation=["README.md"],
        coverage=_empty_coverage(),
        created_at=_CREATED,
    )
    record.documentation.append("/home/alice/private/README.md")
    record.coverage.documentation.append(r"C:\Users\Alice\private\README.md")

    with pytest.raises(ValueError, match="repository-relative"):
        record.to_public_dict()


def test_public_dict_revalidates_mutated_coverage_documentation_paths():
    record = RunRecord(
        run_id="run-mutated-coverage-doc",
        repository_path="/home/alice/project",
        repository_label="project",
        documentation=["README.md"],
        coverage=_empty_coverage(),
        created_at=_CREATED,
    )
    record.coverage.documentation.append("/home/alice/private/README.md")

    with pytest.raises(ValueError, match="repository-relative"):
        record.to_public_dict()


def test_coverage_rejects_non_relative_documentation_paths():
    with pytest.raises(ValidationError, match="repository-relative"):
        build_coverage([], documentation=["/home/alice/private/README.md"])


def test_run_record_normalizes_windows_relative_documentation_paths():
    record = RunRecord(
        run_id="run-windows-doc",
        repository_path=r"C:\Users\Alice\project",
        repository_label="project",
        documentation=[r"docs\setup.md"],
        coverage=build_coverage(
            [],
            documentation=[r"docs\setup.md"],
        ),
        created_at=_CREATED,
    )

    public = record.to_public_dict()

    assert public["documentation"] == ["docs/setup.md"]
    assert public["coverage"]["documentation"] == ["docs/setup.md"]


def test_internal_dump_retains_repository_path_for_storage():
    private_path = r"C:\Users\Alice\private\workspaces\my-service"
    record = RunRecord(
        run_id="run-internal",
        repository_path=private_path,
        repository_label="my-service",
        status="completed",
        created_at=_CREATED,
        finished_at=_FINISHED,
    )

    assert record.model_dump()["repository_path"] == private_path


def test_failed_run_requires_an_error():
    with pytest.raises(ValidationError, match="failed runs require"):
        RunRecord(
            run_id="run-failed",
            repository_path="/tmp/project",
            repository_label="project",
            status="failed",
            created_at=_CREATED,
            finished_at=_FINISHED,
        )


def test_error_is_only_allowed_for_failed_runs():
    with pytest.raises(ValidationError, match="only failed runs"):
        RunRecord(
            run_id="run-complete",
            repository_path="/tmp/project",
            repository_label="project",
            status="completed",
            error="not actually failed",
            created_at=_CREATED,
            finished_at=_FINISHED,
        )


def test_finished_at_cannot_precede_created_at():
    with pytest.raises(ValidationError, match="finished_at"):
        RunRecord(
            run_id="run-invalid",
            repository_path="/tmp/project",
            repository_label="project",
            status="completed",
            created_at=_CREATED,
            finished_at=_CREATED - timedelta(seconds=1),
        )


def test_display_label_does_not_expose_parent_directories():
    label = display_label_for_repository(
        Path("/home/alice/private/workspaces/my-service")
    )

    assert label == "my-service"
    assert "alice" not in label
    assert "/" not in label


def test_display_label_handles_windows_and_posix_paths():
    assert (
        display_label_for_repository(
            r"C:\Users\Alice\private\workspaces\my-service"
        )
        == "my-service"
    )
    assert (
        display_label_for_repository("/home/alice/private/my-service")
        == "my-service"
    )


def test_display_label_falls_back_for_root_paths():
    assert display_label_for_repository(Path.cwd().anchor) == "project"
    assert display_label_for_repository("/") == "project"
    assert display_label_for_repository("C:\\") == "project"


def test_read_commit_revision_returns_none_outside_git(tmp_path: Path):
    assert read_commit_revision(tmp_path) is None


def test_read_commit_revision_returns_head_for_successful_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    calls = []
    revision = "0123456789abcdef0123456789abcdef01234567"

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return _completed(stdout=revision + "\n")

    monkeypatch.setattr(
        "app.core.run_record.subprocess.run",
        fake_run,
    )

    assert read_commit_revision(tmp_path, timeout_seconds=1.5) == revision

    args, kwargs = calls[0]
    assert args == [
        "git",
        "-C",
        str(tmp_path),
        "rev-parse",
        "--verify",
        "HEAD",
    ]
    assert kwargs["timeout"] == 1.5
    assert kwargs["check"] is False


def test_read_commit_revision_returns_none_for_nonzero_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "app.core.run_record.subprocess.run",
        lambda *args, **kwargs: _completed(returncode=1),
    )

    assert read_commit_revision(tmp_path) is None


def test_read_commit_revision_returns_none_on_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(
            cmd="git",
            timeout=kwargs.get("timeout", 1),
        )

    monkeypatch.setattr(
        "app.core.run_record.subprocess.run",
        timeout,
    )

    assert read_commit_revision(tmp_path) is None


def test_create_run_record_handles_missing_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    repository = tmp_path / "alice" / "workspace" / "sample-project"
    repository.mkdir(parents=True)

    def missing_git(*args, **kwargs):
        raise FileNotFoundError("git is not installed")

    monkeypatch.setattr(
        "app.core.run_record.subprocess.run",
        missing_git,
    )

    record = create_run_record(
        run_id="run-no-git",
        repository_path=repository,
        documentation=["README.md"],
        created_at=_CREATED,
    )

    assert record.commit_revision is None
    assert record.repository_path == str(repository.resolve())
    assert record.repository_label == "sample-project"
    assert "alice" not in record.repository_label
    assert record.status == "pending"
    assert record.created_at == _CREATED
