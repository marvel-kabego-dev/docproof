"""Safe application of human-approved DocProof fixes."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from app.core.models import FixSuggestion


class FixApplicationError(Exception):
    """Raised when a fix cannot be applied safely."""

    code = "fix_application_failed"


class RepositoryUnavailableError(FixApplicationError):
    """The repository root cannot be resolved or is not a directory."""

    code = "repository_unavailable"


class InvalidTargetError(FixApplicationError):
    """The fix target is absolute or escapes the repository root."""

    code = "invalid_target"


class TargetMissingError(FixApplicationError):
    """The fix target file does not exist or is not a regular file."""

    code = "target_missing"


class StaleTargetError(FixApplicationError):
    """The target file no longer matches the recorded content hash."""

    code = "stale_target"


@dataclass(frozen=True)
class FixSnapshot:
    """Pre-edit snapshot of a fix target used for crash-safe application."""

    target_path: Path
    original_content: str
    original_hash: str


@dataclass(frozen=True)
class AppliedFix:
    """Result of applying one fix to a repository file."""

    target_path: Path
    original_content: str
    updated_content: str
    changed: bool


def _resolve_target(
    repository_path: str | Path,
    target_file: str,
) -> Path:
    """Resolve a fix target while preventing repository escape."""

    root = Path(repository_path).resolve()

    if not root.is_dir():
        raise RepositoryUnavailableError(
            "The repository directory is no longer available."
        )

    relative_target = Path(target_file)

    if relative_target.is_absolute():
        raise InvalidTargetError(
            "Absolute target paths are not allowed."
        )

    target = (root / relative_target).resolve()

    try:
        target.relative_to(root)
    except ValueError as exc:
        raise InvalidTargetError(
            "Fix target escapes the repository root."
        ) from exc

    if not target.exists():
        raise TargetMissingError(
            f"Target file does not exist: {target_file}"
        )

    if not target.is_file():
        raise TargetMissingError(
            f"Fix target is not a file: {target_file}"
        )

    return target


def resolve_target(
    repository_path: str | Path,
    target_file: str,
) -> Path:
    """Public wrapper around target resolution for recovery code."""

    return _resolve_target(repository_path, target_file)


def _hash_file(path: Path) -> str:
    """Return the SHA-256 hash of the file's raw bytes."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_target_file(
    repository_path: str | Path,
    target_file: str,
) -> str:
    """Return the target file's SHA-256 hash or raise a safe error."""

    target = _resolve_target(repository_path, target_file)
    return _hash_file(target)


def compute_target_file_hash(
    repository_path: str | Path,
    target_file: str,
) -> str | None:
    """Return the target hash when available, otherwise ``None``.

    Used at suggestion-generation time, where a missing or invalid target must
    not fail the whole verification run; the approval/apply checks handle the
    missing target explicitly later.
    """

    try:
        return hash_target_file(repository_path, target_file)
    except (FixApplicationError, OSError):
        return None


def snapshot_fix(
    repository_path: str | Path,
    fix: FixSuggestion,
) -> FixSnapshot:
    """Resolve the target and capture its exact pre-edit content and hash."""

    target = _resolve_target(
        repository_path,
        fix.target_file,
    )

    try:
        raw_bytes = target.read_bytes()
        original_content = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FixApplicationError(
            "The target file is not valid UTF-8 text."
        ) from exc

    return FixSnapshot(
        target_path=target,
        original_content=original_content,
        original_hash=hashlib.sha256(raw_bytes).hexdigest(),
    )


def _parse_diff(
    diff: str,
) -> tuple[list[str], list[str]]:
    """Extract removed and added lines from a DocProof fix diff."""

    removed: list[str] = []
    added: list[str] = []

    for line in diff.splitlines():
        if line.startswith("--- "):
            continue

        if line.startswith("+++ "):
            continue

        if line.startswith("@@"):
            continue

        if line.startswith("-"):
            removed.append(line[1:])
            continue

        if line.startswith("+"):
            added.append(line[1:])

    if not removed and not added:
        raise FixApplicationError(
            "Fix does not contain any file changes."
        )

    return removed, added


def _apply_content_change(
    content: str,
    removed: list[str],
    added: list[str],
) -> tuple[str, bool]:
    """Apply one deterministic patch to text content."""

    old_block = "\n".join(removed)
    new_block = "\n".join(added)

    # Replacement or deletion.
    if removed:
        occurrences = content.count(old_block)

        if occurrences == 1:
            updated = content.replace(
                old_block,
                new_block,
                1,
            )

            return updated, updated != content

        # Idempotent case:
        # old text is already gone and replacement is present.
        if (
            occurrences == 0
            and added
            and new_block in content
        ):
            return content, False

        if occurrences == 0:
            raise FixApplicationError(
                "The expected original text was not found. "
                "The file may have changed since verification."
            )

        raise FixApplicationError(
            "The expected original text occurs more than once. "
            "Refusing to apply an ambiguous fix."
        )

    # Pure insertion.
    if new_block in content:
        return content, False

    if content and not content.endswith("\n"):
        updated = content + "\n" + new_block + "\n"
    else:
        updated = content + new_block + "\n"

    return updated, True


def write_fix_snapshot(
    snapshot: FixSnapshot,
    fix: FixSuggestion,
    *,
    expected_hash: str | None = None,
) -> AppliedFix:
    """Verify the snapshot is still current, then write the fix."""

    try:
        current_hash = _hash_file(snapshot.target_path)
    except FileNotFoundError as exc:
        raise TargetMissingError(
            f"Target file does not exist: {fix.target_file}"
        ) from exc
    except OSError as exc:
        raise FixApplicationError(
            "The target file could not be read."
        ) from exc

    if current_hash != snapshot.original_hash:
        raise StaleTargetError(
            "The target file changed before the fix could be applied."
        )

    if expected_hash is not None and snapshot.original_hash != expected_hash:
        raise StaleTargetError(
            "The target file changed since verification."
        )

    removed, added = _parse_diff(fix.diff)
    updated_content, changed = _apply_content_change(
        snapshot.original_content,
        removed,
        added,
    )

    if changed:
        # Write raw bytes so the platform's newline translation cannot alter
        # the exact file content or the hash used for staleness checks.
        snapshot.target_path.write_bytes(
            updated_content.encode("utf-8")
        )

    return AppliedFix(
        target_path=snapshot.target_path,
        original_content=snapshot.original_content,
        updated_content=updated_content,
        changed=changed,
    )


def apply_fix(
    repository_path: str | Path,
    fix: FixSuggestion,
) -> AppliedFix:
    """Apply exactly one approved FixSuggestion to a repository file."""

    snapshot = snapshot_fix(
        repository_path,
        fix,
    )
    return write_fix_snapshot(snapshot, fix)


def restore_snapshot(snapshot: FixSnapshot) -> None:
    """Restore a file to the exact bytes captured in the snapshot."""

    snapshot.target_path.write_bytes(
        snapshot.original_content.encode("utf-8")
    )


def rollback_fix(
    applied_fix: AppliedFix,
) -> None:
    """Restore a file to its exact pre-fix contents."""

    applied_fix.target_path.write_bytes(
        applied_fix.original_content.encode("utf-8")
    )
