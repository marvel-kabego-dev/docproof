"""Pydantic models that exactly mirror frontend/src/types.ts.

Field names are intentionally mixed case to match the TypeScript interface:
  - approvalStatus, evidenceFile, evidenceLines, evidenceSnippet  → camelCase
  - suggested_fix, approved, reverified                           → snake_case (as in TS)

model_config uses populate_by_name=True so both alias and field name work
when constructing instances in Python code.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.core.labels import display_label_for_repository


_WINDOWS_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_PUBLIC_RUN_ERROR = (
    "The verification run failed. Detailed error information is withheld "
    "from public output."
)


def _normalize_documentation_paths(paths: object) -> list[str]:
    if not isinstance(paths, (list, tuple)):
        raise ValueError("documentation paths must be a list")

    normalized: list[str] = []
    for path in paths:
        if not isinstance(path, str) or not path.strip() or "\x00" in path:
            raise ValueError("documentation paths must be non-empty strings")

        portable_path = path.replace("\\", "/")
        if portable_path.startswith("/") or _WINDOWS_DRIVE_PREFIX.match(
            portable_path
        ):
            raise ValueError("documentation paths must be repository-relative")

        parts = portable_path.split("/")
        if ".." in parts:
            raise ValueError("documentation paths must not traverse parents")

        normalized_parts = [
            part for part in parts if part and part != "."
        ]
        if not normalized_parts:
            raise ValueError("documentation paths must name a file")

        normalized.append("/".join(normalized_parts))

    return normalized


# ---------------------------------------------------------------------------
# Literal types (mirror TS union types)
# ---------------------------------------------------------------------------

VerificationArea = Literal[
    "runtime_requirements",
    "commands",
    "config_env",
    "api_docs",
]

CoverageOutcome = Literal[
    "all_generated_checks_passed",
    "issues_found",
    "no_checkable_results",
]

DocumentationScope = Literal["selected", "repository_default"]

RunDocumentationScope = Literal[
    "selected",
    "repository_default",
    "unknown",
]

RunStatus = Literal["pending", "running", "completed", "failed"]

PatchType = Literal["doc_edit", "config_edit", "code_edit"]

ContractResultStatus = Literal["pass", "fail", "warning"]

ApprovalStatus = Literal["pending", "approved", "rejected"]

FixLifecycleState = Literal[
    "proposed",
    "approved",
    "rejected",
    "applying",
    "confirmed",
    "rolled_back",
]

ReverificationOutcome = Literal[
    "confirmed",
    "rolled_back",
    "rollback_failed",
]

Severity = Literal["high", "medium", "low"]


# ---------------------------------------------------------------------------
# Core domain model
# ---------------------------------------------------------------------------

class DocumentationContract(BaseModel):
    """Mirrors the DocumentationContract interface in frontend/src/types.ts."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    area: VerificationArea
    source: str
    claim: str
    expected: str
    actual: str
    status: ContractResultStatus
    evidence: str
    # Optional evidence detail fields — camelCase to match the frontend
    evidenceFile: Optional[str] = None
    evidenceLines: Optional[str] = None
    evidenceSnippet: Optional[str] = None
    suggested_fix: str
    approvalStatus: ApprovalStatus
    approved: bool
    reverified: bool
    severity: Optional[Severity] = None


# ---------------------------------------------------------------------------
# Fix suggestion model
# ---------------------------------------------------------------------------

class FixSuggestion(BaseModel):
    """A structured, actionable fix for a single failing DocumentationContract.

    ``diff`` contains a unified-diff fragment that a developer can apply
    directly (or review) to resolve the discrepancy detected by the
    verification agent.  ``raw_fix`` holds the same information as plain text
    for consumers that do not want to parse diffs.

    ``lifecycle_state`` tracks the mutable fix workflow separately from the
    contract's human ``approvalStatus``. ``target_file_hash`` is the SHA-256 of
    the entire target file's raw bytes captured when the suggestion was
    generated; it is used to detect stale targets before approval and apply.
    """

    model_config = ConfigDict(populate_by_name=True)

    contract_id: str
    area: VerificationArea
    patch_type: PatchType
    target_file: str
    description: str
    diff: str
    raw_fix: str
    lifecycle_state: FixLifecycleState = "proposed"
    lifecycle_reason: Optional[str] = None
    target_file_hash: Optional[str] = None


class FixState(BaseModel):
    """Stored lifecycle and decision metadata for one run-scoped fix."""

    run_id: str
    contract_id: str
    approval_status: ApprovalStatus
    lifecycle_state: FixLifecycleState
    lifecycle_reason: Optional[str] = None
    target_file_hash: Optional[str] = None
    decided_at: Optional[datetime] = None


class FixLifecycleResponse(BaseModel):
    """Public lifecycle state for one fix; contains no repository paths."""

    run_id: str
    contract_id: str
    approval_status: ApprovalStatus
    lifecycle_state: FixLifecycleState
    lifecycle_reason: Optional[str] = None


# ---------------------------------------------------------------------------
# Supporting models
# ---------------------------------------------------------------------------

class VerificationSummary(BaseModel):
    total: int
    passed: int
    failed: int
    warnings: int


class CoverageCategory(BaseModel):
    """Generated verification results for one supported area.

    ``generated_results`` counts contracts produced by rule-based scanners, not
    every claim that appears in the documentation. An empty category is
    explicitly represented as ``no_checkable_results`` rather than a pass.
    """

    area: VerificationArea
    generated_results: int
    passed: int
    failed: int
    warnings: int
    outcome: CoverageOutcome


class VerificationCoverage(BaseModel):
    """Narrow description of what a verification run actually covered."""

    documentation: List[str] = Field(default_factory=list)
    documentation_scope: DocumentationScope = "selected"
    categories: List[CoverageCategory] = Field(default_factory=list)
    generated_results: int = 0

    @field_validator("documentation", mode="before")
    @classmethod
    def _validate_documentation_paths(cls, value: object) -> list[str]:
        return _normalize_documentation_paths(value)


class RunRecord(BaseModel):
    """Durable identity and outcome of one verification run.

    ``repository_path`` is retained for internal operations and appears in
    ``model_dump()``. Public output must use :meth:`to_public_dict`, which omits
    the path and derives a display-only ``repository_label``.
    """

    run_id: str
    repository_path: str
    repository_label: str
    commit_revision: Optional[str] = None
    documentation: List[str] = Field(default_factory=list)
    documentation_scope: RunDocumentationScope = "selected"
    status: RunStatus = "pending"
    error: Optional[str] = None
    summary: Optional[VerificationSummary] = None
    trust_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    coverage: Optional[VerificationCoverage] = None
    created_at: datetime
    finished_at: Optional[datetime] = None
    origin_run_id: Optional[str] = None
    target_contract_id: Optional[str] = None
    reverification_outcome: Optional[ReverificationOutcome] = None
    reverification_reason: Optional[str] = None

    def to_public_dict(self) -> dict:
        """Return a display-safe view that omits the machine path.

        ``model_dump`` is the internal representation (storage and internal
        callers). Anything a person can read — UI, history, logs, CLI — must
        use this method instead.
        """

        data = self.model_dump(mode="json")
        data.pop("repository_path", None)
        data["repository_label"] = display_label_for_repository(
            self.repository_path
        )
        data["documentation"] = _normalize_documentation_paths(
            self.documentation
        )
        if self.error is not None:
            data["error"] = _PUBLIC_RUN_ERROR

        if self.coverage is not None:
            data["coverage"]["documentation"] = _normalize_documentation_paths(
                self.coverage.documentation
            )

        return data

    @field_validator("documentation", mode="before")
    @classmethod
    def _validate_documentation_paths(cls, value: object) -> list[str]:
        return _normalize_documentation_paths(value)

    @model_validator(mode="after")
    def _validate_lifecycle(self) -> RunRecord:
        # The label is always derived from the internal path so a
        # caller-supplied value cannot expose a parent directory.
        self.repository_label = display_label_for_repository(
            self.repository_path
        )

        if self.status == "failed" and not (self.error or "").strip():
            raise ValueError("failed runs require an error message")

        if self.status != "failed" and self.error:
            raise ValueError("only failed runs may carry an error")

        if (
            self.summary is not None
            and self.coverage is not None
            and self.summary.total != self.coverage.generated_results
        ):
            raise ValueError(
                "summary.total must match coverage.generated_results"
            )

        if (
            self.finished_at is not None
            and self.finished_at < self.created_at
        ):
            raise ValueError(
                "finished_at must not be earlier than created_at"
            )

        return self


class ProjectSelection(BaseModel):
    """Request body for POST /verify."""
    repository: str
    branch: str
    documentation: List[str]


class VerificationContext(BaseModel):
    """Repository information retained for approval and reverification."""

    repository_path: str
    backend_path: Optional[str] = None
    documentation: List[str] = Field(default_factory=list)


class TrustScoreResponse(BaseModel):
    score: float


# ---------------------------------------------------------------------------
# History run model
# ---------------------------------------------------------------------------

class HistoryRunSummary(BaseModel):
    total: int
    passed: int
    failed: int
    warnings: int


class HistoryRun(BaseModel):
    """A single persisted verification or reverification run."""

    id: str
    date: str
    repository: str
    branch: str
    runType: str
    commit: str
    trustScore: float
    summary: HistoryRunSummary
    current: bool
