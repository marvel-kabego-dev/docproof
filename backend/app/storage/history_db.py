"""Persistent, versioned SQLite storage for DocProof verification runs.

The database keeps three run-scoped tables:

* ``runs`` — one durable :class:`~app.core.models.RunRecord` per run.
* ``contracts`` — generated contracts, keyed by ``(run_id, contract_id)``.
* ``fixes`` — generated fix suggestions and human approval/rejection state,
  keyed by ``(run_id, contract_id)``.

Every table is linked to ``runs`` by ``run_id`` and foreign-key cascades remove
child rows when a run is deleted (for example when a failed re-verification is
rolled back).

Schema changes are migrations. ``PRAGMA user_version`` records the schema
version. Version 0 is the historical database created by DocProof before this
module gained the run-scoped tables; migrating it creates the new tables and
copies existing ``history_runs`` rows into ``runs`` without deleting history.
Version 2 corrects the scope of version-1 compatibility rows whose documentation
selection was not persisted. Version 3 adds re-verification lineage, the fix
lifecycle state, whole-file target hashes, and crash-recovery backups without
deleting or rewriting existing rows.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from app.core.labels import display_label_for_repository
from app.core.models import (
    DocumentationContract,
    FixState,
    FixSuggestion,
    RunRecord,
    VerificationCoverage,
    VerificationSummary,
)

SCHEMA_VERSION = 3

_LEGACY_LOCAL_COMMIT = "local"
_APPROVAL_STATUSES = {"pending", "approved", "rejected"}
_LIFECYCLE_STATES = {
    "proposed",
    "approved",
    "rejected",
    "applying",
    "confirmed",
    "rolled_back",
}
_UNSET = object()


# ---------------------------------------------------------------------------
# Connection and schema management
# ---------------------------------------------------------------------------


def _database_path() -> Path:
    override = os.getenv("DOCPROOF_HISTORY_DB")

    if override:
        return Path(override).expanduser().resolve()

    backend_root = Path(__file__).resolve().parents[2]

    return backend_root / ".docproof" / "history.db"


def _connect() -> sqlite3.Connection:
    path = _database_path()

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    # Cascades remove contracts and fixes when their run is deleted.
    connection.execute("PRAGMA foreign_keys = ON")

    return connection


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    """Yield a connection, commit on success, and always close it."""

    connection = _connect()

    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _table_exists(
    connection: sqlite3.Connection,
    name: str,
) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table' AND name = ?
        """,
        (name,),
    ).fetchone()

    return row is not None


def _create_v1_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            repository_path TEXT NOT NULL,
            repository_label TEXT NOT NULL,
            commit_revision TEXT,
            documentation TEXT NOT NULL DEFAULT '[]',
            documentation_scope TEXT NOT NULL DEFAULT 'unknown',
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT,
            summary TEXT,
            trust_score REAL,
            coverage TEXT,
            created_at TEXT NOT NULL,
            finished_at TEXT,
            branch TEXT,
            run_type TEXT
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS contracts (
            run_id TEXT NOT NULL,
            contract_id TEXT NOT NULL,
            area TEXT NOT NULL,
            source TEXT NOT NULL,
            claim TEXT NOT NULL,
            expected TEXT NOT NULL,
            actual TEXT NOT NULL,
            status TEXT NOT NULL,
            evidence TEXT NOT NULL,
            evidence_file TEXT,
            evidence_lines TEXT,
            evidence_snippet TEXT,
            suggested_fix TEXT NOT NULL,
            approval_status TEXT NOT NULL DEFAULT 'pending',
            approved INTEGER NOT NULL DEFAULT 0,
            reverified INTEGER NOT NULL DEFAULT 0,
            severity TEXT,
            PRIMARY KEY (run_id, contract_id),
            FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS fixes (
            run_id TEXT NOT NULL,
            contract_id TEXT NOT NULL,
            area TEXT NOT NULL,
            patch_type TEXT NOT NULL,
            target_file TEXT NOT NULL,
            description TEXT NOT NULL,
            diff TEXT NOT NULL,
            raw_fix TEXT NOT NULL,
            approval_status TEXT NOT NULL DEFAULT 'pending',
            decided_at TEXT,
            PRIMARY KEY (run_id, contract_id),
            FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
        )
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_contracts_run_id
        ON contracts(run_id)
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_fixes_run_id
        ON fixes(run_id)
        """
    )


def _migrate_legacy_history(connection: sqlite3.Connection) -> None:
    """Copy version-0 ``history_runs`` rows into the run-scoped table.

    The old table only stored a completed run summary, so scope, coverage, and
    selected documentation were never recorded. Those fields are left empty
    rather than invented. The original table is retained so no existing data is
    destroyed by the upgrade.
    """

    if not _table_exists(connection, "history_runs"):
        return

    rows = connection.execute("SELECT * FROM history_runs").fetchall()

    for row in rows:
        summary = _dump_json(
            {
                "total": int(row["total"]),
                "passed": int(row["passed"]),
                "failed": int(row["failed"]),
                "warnings": int(row["warnings"]),
            }
        )

        commit_ref = row["commit_ref"]
        revision = (
            None
            if not commit_ref or commit_ref == _LEGACY_LOCAL_COMMIT
            else commit_ref
        )
        created_at = row["created_at"]

        connection.execute(
            """
            INSERT OR IGNORE INTO runs (
                run_id,
                repository_path,
                repository_label,
                commit_revision,
                documentation,
                documentation_scope,
                status,
                error,
                summary,
                trust_score,
                coverage,
                created_at,
                finished_at,
                branch,
                run_type
            )
            VALUES (?, ?, ?, ?, '[]', 'unknown', 'completed', NULL, ?, ?, NULL,
                    ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["repository"],
                display_label_for_repository(row["repository"]),
                revision,
                summary,
                float(row["trust_score"]),
                created_at,
                created_at,
                row["branch"],
                row["run_type"],
            ),
        )


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    """Mark scope as unknown where schema v1 could not have recorded it."""

    connection.execute(
        """
        UPDATE runs
        SET documentation_scope = 'unknown'
        WHERE documentation_scope = 'selected'
          AND documentation = '[]'
          AND coverage IS NULL
          AND run_type IS NOT NULL
        """
    )


def _table_columns(
    connection: sqlite3.Connection,
    table: str,
) -> set[str]:
    return {
        str(row[1])
        for row in connection.execute(
            f"PRAGMA table_info({table})"
        ).fetchall()
    }


def _add_column(
    connection: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
) -> None:
    if column in _table_columns(connection, table):
        return

    connection.execute(
        f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
    )


def _migrate_v2_to_v3(connection: sqlite3.Connection) -> None:
    """Add re-verification lineage, fix lifecycle, hashes, and backups.

    Existing rows are preserved. Legacy fix decisions are copied into the new
    lifecycle state: approved/rejected fixes keep their decision, and all other
    fixes start as ``proposed``. No hash or lineage is invented for old rows.
    """

    for column, definition in (
        ("origin_run_id", "TEXT"),
        ("target_contract_id", "TEXT"),
        ("reverification_outcome", "TEXT"),
        ("reverification_reason", "TEXT"),
    ):
        _add_column(connection, "runs", column, definition)

    for column, definition in (
        ("lifecycle_state", "TEXT NOT NULL DEFAULT 'proposed'"),
        ("lifecycle_reason", "TEXT"),
        ("target_file_hash", "TEXT"),
        ("backup_content", "TEXT"),
    ):
        _add_column(connection, "fixes", column, definition)

    connection.execute(
        """
        UPDATE fixes
        SET lifecycle_state = CASE approval_status
            WHEN 'approved' THEN 'approved'
            WHEN 'rejected' THEN 'rejected'
            ELSE 'proposed'
        END
        WHERE lifecycle_state = 'proposed'
          AND approval_status IN ('approved', 'rejected')
        """
    )


def _migrate(connection: sqlite3.Connection) -> None:
    version = int(
        connection.execute("PRAGMA user_version").fetchone()[0]
    )

    if version > SCHEMA_VERSION:
        raise RuntimeError(
            "The history database schema is newer than this DocProof "
            f"version supports ({version} > {SCHEMA_VERSION})."
        )

    if version == 0:
        _create_v1_tables(connection)
        _migrate_legacy_history(connection)
        version = 1

    if version == 1:
        _migrate_v1_to_v2(connection)
        version = 2

    if version == 2:
        _migrate_v2_to_v3(connection)
        version = 3

    connection.execute(f"PRAGMA user_version = {version}")


def init_db() -> None:
    """Create or migrate the SQLite schema to the current version."""

    with _connection() as connection:
        _migrate(connection)


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------


def _dump_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _load_json(value: Any, default: Any) -> Any:
    if value is None:
        return default

    if isinstance(value, (dict, list)):
        return value

    try:
        return json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Malformed JSON in persisted history data."
        ) from exc


def _summary_dict(summary: Any) -> dict:
    if hasattr(summary, "model_dump"):
        return summary.model_dump()

    return dict(summary)


def _require_run(
    connection: sqlite3.Connection,
    run_id: str,
) -> None:
    row = connection.execute(
        "SELECT 1 FROM runs WHERE run_id = ?",
        (run_id,),
    ).fetchone()

    if row is None:
        raise ValueError(f"unknown run_id: {run_id}")


# ---------------------------------------------------------------------------
# Run records
# ---------------------------------------------------------------------------


def new_history_run_id() -> str:
    """Create an ID that can be used to roll back a partially completed save."""

    return "run-" + uuid.uuid4().hex[:12]


def save_run_record(
    record: RunRecord,
    *,
    branch: str | None = None,
    run_type: str | None = None,
) -> RunRecord:
    """Insert or update one complete run record.

    Re-saving the same ``run_id`` updates a run from ``running`` to
    ``completed``/``failed`` without deleting its child contracts or fixes.
    """

    init_db()

    data = record.model_dump(mode="json")

    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO runs (
                run_id,
                repository_path,
                repository_label,
                commit_revision,
                documentation,
                documentation_scope,
                status,
                error,
                summary,
                trust_score,
                coverage,
                created_at,
                finished_at,
                branch,
                run_type,
                origin_run_id,
                target_contract_id,
                reverification_outcome,
                reverification_reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                repository_path = excluded.repository_path,
                repository_label = excluded.repository_label,
                commit_revision = excluded.commit_revision,
                documentation = excluded.documentation,
                documentation_scope = excluded.documentation_scope,
                status = excluded.status,
                error = excluded.error,
                summary = excluded.summary,
                trust_score = excluded.trust_score,
                coverage = excluded.coverage,
                created_at = excluded.created_at,
                finished_at = excluded.finished_at,
                branch = COALESCE(excluded.branch, runs.branch),
                run_type = COALESCE(excluded.run_type, runs.run_type),
                origin_run_id = excluded.origin_run_id,
                target_contract_id = excluded.target_contract_id,
                reverification_outcome = excluded.reverification_outcome,
                reverification_reason = excluded.reverification_reason
            """,
            (
                data["run_id"],
                data["repository_path"],
                data["repository_label"],
                data["commit_revision"],
                _dump_json(data["documentation"]),
                data["documentation_scope"],
                data["status"],
                data["error"],
                (
                    _dump_json(data["summary"])
                    if data["summary"] is not None
                    else None
                ),
                data["trust_score"],
                (
                    _dump_json(data["coverage"])
                    if data["coverage"] is not None
                    else None
                ),
                data["created_at"],
                data["finished_at"],
                branch,
                run_type,
                data.get("origin_run_id"),
                data.get("target_contract_id"),
                data.get("reverification_outcome"),
                data.get("reverification_reason"),
            ),
        )

    return record


def _row_to_run_record(row: sqlite3.Row) -> RunRecord:
    summary_data = _load_json(row["summary"], None)
    coverage_data = _load_json(row["coverage"], None)

    return RunRecord(
        run_id=row["run_id"],
        repository_path=row["repository_path"],
        repository_label=row["repository_label"],
        commit_revision=row["commit_revision"],
        documentation=_load_json(row["documentation"], []),
        documentation_scope=row["documentation_scope"],
        status=row["status"],
        error=row["error"],
        summary=(
            VerificationSummary(**summary_data)
            if summary_data is not None
            else None
        ),
        trust_score=row["trust_score"],
        coverage=(
            VerificationCoverage(**coverage_data)
            if coverage_data is not None
            else None
        ),
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        origin_run_id=row["origin_run_id"],
        target_contract_id=row["target_contract_id"],
        reverification_outcome=row["reverification_outcome"],
        reverification_reason=row["reverification_reason"],
    )


def get_run_record(run_id: str) -> RunRecord | None:
    """Return one stored run, or ``None`` when the ID is unknown."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()

    if row is None:
        return None

    return _row_to_run_record(row)


def get_run_type(run_id: str) -> str | None:
    """Return the stored run type for one run, or ``None``."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            "SELECT run_type FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()

    if row is None or row["run_type"] is None:
        return None

    return str(row["run_type"])


def list_run_records(
    *,
    status: str | None = None,
    limit: int = 100,
) -> list[RunRecord]:
    """Return persisted runs newest first, optionally filtered by status."""

    init_db()

    query = "SELECT * FROM runs"
    parameters: list[Any] = []

    if status is not None:
        query += " WHERE status = ?"
        parameters.append(status)

    query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    parameters.append(limit)

    with _connection() as connection:
        rows = connection.execute(query, parameters).fetchall()

    return [_row_to_run_record(row) for row in rows]


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------


def _contract_row(
    run_id: str,
    contract: DocumentationContract,
) -> tuple:
    data = contract.model_dump(mode="json")

    return (
        run_id,
        data["id"],
        data["area"],
        data["source"],
        data["claim"],
        data["expected"],
        data["actual"],
        data["status"],
        data["evidence"],
        data.get("evidenceFile"),
        data.get("evidenceLines"),
        data.get("evidenceSnippet"),
        data["suggested_fix"],
        data["approvalStatus"],
        int(bool(data["approved"])),
        int(bool(data["reverified"])),
        data.get("severity"),
    )


def save_contracts(
    run_id: str,
    contracts: Sequence[DocumentationContract],
) -> None:
    """Replace all contracts stored for one run."""

    init_db()

    rows = [_contract_row(run_id, contract) for contract in contracts]

    with _connection() as connection:
        _require_run(connection, run_id)

        connection.execute(
            "DELETE FROM contracts WHERE run_id = ?",
            (run_id,),
        )

        connection.executemany(
            """
            INSERT INTO contracts (
                run_id,
                contract_id,
                area,
                source,
                claim,
                expected,
                actual,
                status,
                evidence,
                evidence_file,
                evidence_lines,
                evidence_snippet,
                suggested_fix,
                approval_status,
                approved,
                reverified,
                severity
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )


def _row_to_contract(row: sqlite3.Row) -> DocumentationContract:
    return DocumentationContract(
        id=row["contract_id"],
        area=row["area"],
        source=row["source"],
        claim=row["claim"],
        expected=row["expected"],
        actual=row["actual"],
        status=row["status"],
        evidence=row["evidence"],
        evidenceFile=row["evidence_file"],
        evidenceLines=row["evidence_lines"],
        evidenceSnippet=row["evidence_snippet"],
        suggested_fix=row["suggested_fix"],
        approvalStatus=row["approval_status"],
        approved=bool(row["approved"]),
        reverified=bool(row["reverified"]),
        severity=row["severity"],
    )


def get_contracts(run_id: str) -> list[DocumentationContract]:
    """Return the contracts belonging to exactly one run."""

    init_db()

    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM contracts
            WHERE run_id = ?
            ORDER BY rowid
            """,
            (run_id,),
        ).fetchall()

    return [_row_to_contract(row) for row in rows]


def get_contract(
    run_id: str,
    contract_id: str,
) -> DocumentationContract | None:
    """Return one contract from one run, never from another run."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM contracts
            WHERE run_id = ? AND contract_id = ?
            """,
            (run_id, contract_id),
        ).fetchone()

    if row is None:
        return None

    return _row_to_contract(row)


def set_contract_approval(
    run_id: str,
    contract_id: str,
    status: str,
) -> bool:
    """Record a human approval/rejection decision for one contract."""

    if status not in _APPROVAL_STATUSES:
        raise ValueError(
            "status must be 'pending', 'approved', or 'rejected'"
        )

    init_db()

    with _connection() as connection:
        cursor = connection.execute(
            """
            UPDATE contracts
            SET approval_status = ?, approved = ?
            WHERE run_id = ? AND contract_id = ?
            """,
            (
                status,
                int(status == "approved"),
                run_id,
                contract_id,
            ),
        )
        updated = cursor.rowcount > 0

    return updated


# ---------------------------------------------------------------------------
# Fixes
# ---------------------------------------------------------------------------


def save_fixes(
    run_id: str,
    fixes: Sequence[FixSuggestion],
) -> None:
    """Replace one run's fix suggestions while preserving decisions.

    The current (non-run-scoped) fix workflow can regenerate fixes after a
    re-verification. Existing approval/rejection decisions for contract IDs
    that still have a fix are retained; decisions for removed fixes are
    discarded with the row.
    """

    init_db()

    rows = []
    for fix in fixes:
        data = fix.model_dump(mode="json")
        rows.append(
            (
                run_id,
                data["contract_id"],
                data["area"],
                data["patch_type"],
                data["target_file"],
                data["description"],
                data["diff"],
                data["raw_fix"],
                data.get("lifecycle_state") or "proposed",
                data.get("lifecycle_reason"),
                data.get("target_file_hash"),
            )
        )

    retained_ids = {row[1] for row in rows}

    with _connection() as connection:
        _require_run(connection, run_id)

        existing_ids = {
            str(row["contract_id"])
            for row in connection.execute(
                "SELECT contract_id FROM fixes WHERE run_id = ?",
                (run_id,),
            ).fetchall()
        }

        stale_ids = existing_ids - retained_ids
        if stale_ids:
            connection.executemany(
                "DELETE FROM fixes WHERE run_id = ? AND contract_id = ?",
                [(run_id, contract_id) for contract_id in stale_ids],
            )

        connection.executemany(
            """
            INSERT INTO fixes (
                run_id,
                contract_id,
                area,
                patch_type,
                target_file,
                description,
                diff,
                raw_fix,
                lifecycle_state,
                lifecycle_reason,
                target_file_hash
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, contract_id) DO UPDATE SET
                area = excluded.area,
                patch_type = excluded.patch_type,
                target_file = excluded.target_file,
                description = excluded.description,
                diff = excluded.diff,
                raw_fix = excluded.raw_fix,
                target_file_hash = COALESCE(
                    excluded.target_file_hash,
                    fixes.target_file_hash
                )
            """,
            rows,
        )


def _row_to_fix(row: sqlite3.Row) -> FixSuggestion:
    return FixSuggestion(
        contract_id=row["contract_id"],
        area=row["area"],
        patch_type=row["patch_type"],
        target_file=row["target_file"],
        description=row["description"],
        diff=row["diff"],
        raw_fix=row["raw_fix"],
        lifecycle_state=row["lifecycle_state"] or "proposed",
        lifecycle_reason=row["lifecycle_reason"],
        target_file_hash=row["target_file_hash"],
    )


def get_fixes(run_id: str) -> list[FixSuggestion]:
    """Return the fix suggestions belonging to exactly one run."""

    init_db()

    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM fixes
            WHERE run_id = ?
            ORDER BY rowid
            """,
            (run_id,),
        ).fetchall()

    return [_row_to_fix(row) for row in rows]


def get_fix(
    run_id: str,
    contract_id: str,
) -> FixSuggestion | None:
    """Return one fix from one run, never from another run."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM fixes
            WHERE run_id = ? AND contract_id = ?
            """,
            (run_id, contract_id),
        ).fetchone()

    if row is None:
        return None

    return _row_to_fix(row)


def set_fix_approval(
    run_id: str,
    contract_id: str,
    status: str,
    *,
    decided_at: datetime | None = None,
) -> bool:
    """Record a human approval/rejection decision for one fix."""

    if status not in _APPROVAL_STATUSES:
        raise ValueError(
            "status must be 'pending', 'approved', or 'rejected'"
        )

    if status == "pending":
        decision_time = None
    else:
        decision_time = (
            decided_at or datetime.now(timezone.utc)
        ).isoformat()

    init_db()

    with _connection() as connection:
        cursor = connection.execute(
            """
            UPDATE fixes
            SET approval_status = ?, decided_at = ?
            WHERE run_id = ? AND contract_id = ?
            """,
            (
                status,
                decision_time,
                run_id,
                contract_id,
            ),
        )
        updated = cursor.rowcount > 0

    return updated


def get_fix_approval(
    run_id: str,
    contract_id: str,
) -> str | None:
    """Return the stored approval state for one fix, or ``None``."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            """
            SELECT approval_status
            FROM fixes
            WHERE run_id = ? AND contract_id = ?
            """,
            (run_id, contract_id),
        ).fetchone()

    if row is None:
        return None

    return str(row["approval_status"])


def get_fix_state(
    run_id: str,
    contract_id: str,
) -> FixState | None:
    """Return one fix's lifecycle and decision metadata, or ``None``."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            """
            SELECT
                run_id,
                contract_id,
                approval_status,
                lifecycle_state,
                lifecycle_reason,
                target_file_hash,
                decided_at
            FROM fixes
            WHERE run_id = ? AND contract_id = ?
            """,
            (run_id, contract_id),
        ).fetchone()

    if row is None:
        return None

    return FixState(
        run_id=row["run_id"],
        contract_id=row["contract_id"],
        approval_status=row["approval_status"],
        lifecycle_state=row["lifecycle_state"] or "proposed",
        lifecycle_reason=row["lifecycle_reason"],
        target_file_hash=row["target_file_hash"],
        decided_at=row["decided_at"],
    )


def get_fix_backup(
    run_id: str,
    contract_id: str,
) -> str | None:
    """Return the crash-recovery backup content for one fix, if present."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            """
            SELECT backup_content
            FROM fixes
            WHERE run_id = ? AND contract_id = ?
            """,
            (run_id, contract_id),
        ).fetchone()

    if row is None:
        return None

    return row["backup_content"]


def set_fix_decision(
    run_id: str,
    contract_id: str,
    status: str,
    *,
    expected_states: Sequence[str] = ("proposed",),
    target_file_hash: str | None = None,
    decided_at: datetime | None = None,
) -> bool:
    """Atomically record a human decision and its lifecycle transition."""

    if status not in {"approved", "rejected"}:
        raise ValueError("status must be 'approved' or 'rejected'")

    if not expected_states:
        return False

    decision_time = (
        decided_at or datetime.now(timezone.utc)
    ).isoformat()
    placeholders = ", ".join("?" for _ in expected_states)

    init_db()

    with _connection() as connection:
        cursor = connection.execute(
            f"""
            UPDATE fixes
            SET approval_status = ?,
                lifecycle_state = ?,
                lifecycle_reason = NULL,
                decided_at = ?,
                target_file_hash = COALESCE(
                    ?,
                    target_file_hash
                )
            WHERE run_id = ?
              AND contract_id = ?
              AND lifecycle_state IN ({placeholders})
            """,
            (
                status,
                status,
                decision_time,
                target_file_hash,
                run_id,
                contract_id,
                *expected_states,
            ),
        )
        updated = cursor.rowcount > 0

        if updated:
            connection.execute(
                """
                UPDATE contracts
                SET approval_status = ?, approved = ?
                WHERE run_id = ? AND contract_id = ?
                """,
                (
                    status,
                    int(status == "approved"),
                    run_id,
                    contract_id,
                ),
            )

    return updated


def set_fix_lifecycle(
    run_id: str,
    contract_id: str,
    state: str,
    *,
    expected_states: Sequence[str],
    reason: str | None = None,
    backup_content: object = _UNSET,
    clear_backup: bool = False,
    target_file_hash: object = _UNSET,
) -> bool:
    """Transition one fix only when it is in an expected current state."""

    if state not in _LIFECYCLE_STATES:
        raise ValueError(
            "state must be a supported fix lifecycle state"
        )

    if not expected_states:
        return False

    assignments = [
        "lifecycle_state = ?",
        "lifecycle_reason = ?",
    ]
    parameters: list[Any] = [state, reason]

    if backup_content is not _UNSET:
        assignments.append("backup_content = ?")
        parameters.append(backup_content)

    if clear_backup:
        assignments.append("backup_content = NULL")

    if target_file_hash is not _UNSET:
        assignments.append("target_file_hash = ?")
        parameters.append(target_file_hash)

    placeholders = ", ".join("?" for _ in expected_states)
    parameters.extend([run_id, contract_id, *expected_states])

    init_db()

    with _connection() as connection:
        cursor = connection.execute(
            f"""
            UPDATE fixes
            SET {", ".join(assignments)}
            WHERE run_id = ?
              AND contract_id = ?
              AND lifecycle_state IN ({placeholders})
            """,
            parameters,
        )
        updated = cursor.rowcount > 0

    return updated


def list_fix_states(
    lifecycle_state: str,
) -> list[tuple[str, str]]:
    """Return ``(run_id, contract_id)`` pairs in one lifecycle state."""

    if lifecycle_state not in _LIFECYCLE_STATES:
        raise ValueError(
            "lifecycle_state must be a supported fix lifecycle state"
        )

    init_db()

    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT run_id, contract_id
            FROM fixes
            WHERE lifecycle_state = ?
            ORDER BY rowid
            """,
            (lifecycle_state,),
        ).fetchall()

    return [
        (str(row["run_id"]), str(row["contract_id"]))
        for row in rows
    ]


def find_reverification_successor(
    origin_run_id: str,
    target_contract_id: str,
) -> RunRecord | None:
    """Return the newest successor run for one origin fix, or ``None``."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM runs
            WHERE origin_run_id = ?
              AND target_contract_id = ?
              AND run_type = 'reverify'
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (origin_run_id, target_contract_id),
        ).fetchone()

    if row is None:
        return None

    return _row_to_run_record(row)


# ---------------------------------------------------------------------------
# Legacy history API
# ---------------------------------------------------------------------------


def _row_to_public(
    row: sqlite3.Row,
    *,
    current: bool = False,
) -> dict:
    summary = _load_json(row["summary"], {}) or {}

    return {
        "id": row["run_id"],
        "date": row["created_at"],
        "repository": row["repository_label"],
        "branch": row["branch"] or "main",
        "runType": row["run_type"] or "verify",
        "commit": row["commit_revision"] or _LEGACY_LOCAL_COMMIT,
        "trustScore": round(
            float(row["trust_score"]),
            2,
        ),
        "summary": {
            "total": int(summary.get("total", 0)),
            "passed": int(summary.get("passed", 0)),
            "failed": int(summary.get("failed", 0)),
            "warnings": int(summary.get("warnings", 0)),
        },
        "current": current,
    }


def save_history_run(
    *,
    repository: str,
    branch: str,
    run_type: str,
    trust_score: float,
    summary: Any,
    commit_ref: str = _LEGACY_LOCAL_COMMIT,
    run_id: str | None = None,
) -> dict:
    """Persist one successful verification or reverification run.

    This compatibility entry point stores the same summary fields the legacy
    history screen expects in the run-scoped ``runs`` table.
    """

    if run_type not in {
        "verify",
        "reverify",
    }:
        raise ValueError(
            "run_type must be 'verify' or 'reverify'"
        )

    init_db()

    data = _summary_dict(summary)

    run_id = run_id or new_history_run_id()

    created_at = datetime.now(
        timezone.utc
    ).isoformat()

    revision = (
        None
        if not commit_ref or commit_ref == _LEGACY_LOCAL_COMMIT
        else commit_ref
    )

    summary_json = _dump_json(
        {
            "total": int(data["total"]),
            "passed": int(data["passed"]),
            "failed": int(data["failed"]),
            "warnings": int(data["warnings"]),
        }
    )

    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO runs (
                run_id,
                repository_path,
                repository_label,
                commit_revision,
                documentation,
                documentation_scope,
                status,
                error,
                summary,
                trust_score,
                coverage,
                created_at,
                finished_at,
                branch,
                run_type
            )
            VALUES (?, ?, ?, ?, '[]', 'unknown', 'completed', NULL, ?, ?, NULL,
                    ?, ?, ?, ?)
            """,
            (
                run_id,
                repository,
                display_label_for_repository(repository),
                revision,
                summary_json,
                float(trust_score),
                created_at,
                created_at,
                branch or "main",
                run_type,
            ),
        )

    return {
        "id": run_id,
        "date": created_at,
        "repository": display_label_for_repository(repository),
        "branch": branch or "main",
        "runType": run_type,
        "commit": commit_ref,
        "trustScore": round(
            float(trust_score),
            2,
        ),
        "summary": {
            "total": int(data["total"]),
            "passed": int(data["passed"]),
            "failed": int(data["failed"]),
            "warnings": int(data["warnings"]),
        },
        "current": True,
    }


def delete_history_run(run_id: str) -> None:
    """Delete one run and its child rows, for rolling back a failed operation."""

    init_db()

    with _connection() as connection:
        connection.execute(
            "DELETE FROM runs WHERE run_id = ?",
            (run_id,),
        )


def get_history(
    *,
    repository: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Return newest completed verification runs first.

    Runs still in progress, failed runs, and runs without a score/summary are
    not shown in the legacy history view.
    """

    init_db()

    query = """
        SELECT *
        FROM runs
        WHERE status = 'completed'
          AND trust_score IS NOT NULL
          AND summary IS NOT NULL
    """
    parameters: list[Any] = []

    if repository:
        query += " AND repository_path = ?"
        parameters.append(repository)

    query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    parameters.append(limit)

    with _connection() as connection:
        rows = connection.execute(query, parameters).fetchall()

    return [
        _row_to_public(
            row,
            current=(index == 0),
        )
        for index, row in enumerate(rows)
    ]


def get_latest_branch(
    repository: str,
) -> str | None:
    """Return the branch from the latest run for a repository."""

    init_db()

    with _connection() as connection:
        row = connection.execute(
            """
            SELECT branch
            FROM runs
            WHERE repository_path = ? AND branch IS NOT NULL
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (repository,),
        ).fetchone()

    if row is None:
        return None

    return str(row["branch"])


def clear_history() -> None:
    """Delete history rows. Primarily used by tests."""

    init_db()

    with _connection() as connection:
        connection.execute("DELETE FROM runs")

        if _table_exists(connection, "history_runs"):
            connection.execute("DELETE FROM history_runs")
