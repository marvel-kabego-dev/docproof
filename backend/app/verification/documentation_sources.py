"""Resolve user-selected documentation files within a local repository."""
from __future__ import annotations

from pathlib import Path


_SUPPORTED_SUFFIXES = {".md", ".markdown", ".rst", ".txt"}


class DocumentationSelectionError(ValueError):
    """Raised when a selected documentation path is invalid."""


def resolve_documentation_paths(
    repository_path: str | Path,
    documentation: list[str] | None,
) -> list[Path] | None:
    """Return selected documentation files, or ``None`` for default discovery.

    Selected paths must be relative to the repository, remain inside it after
    symlink resolution, and point to supported documentation files.
    """

    if documentation is None:
        return None

    root = Path(repository_path).resolve()
    if not documentation:
        raise DocumentationSelectionError(
            "Select at least one documentation file to verify."
        )

    resolved_paths: list[Path] = []
    seen: set[Path] = set()

    for raw_path in documentation:
        value = raw_path.strip()
        if not value:
            continue

        relative_path = Path(value)
        if relative_path.is_absolute() or relative_path.drive or relative_path.anchor:
            raise DocumentationSelectionError(
                f"Documentation paths must be relative to the repository: {value}"
            )

        try:
            resolved = (root / relative_path).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise DocumentationSelectionError(
                f"Invalid documentation path: {value}"
            ) from exc

        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise DocumentationSelectionError(
                f"Documentation path escapes the repository: {value}"
            ) from exc

        if resolved.suffix.lower() not in _SUPPORTED_SUFFIXES:
            raise DocumentationSelectionError(
                f"Unsupported documentation file type: {value}"
            )

        if not resolved.is_file():
            raise DocumentationSelectionError(
                f"Documentation file does not exist: {value}"
            )

        if resolved not in seen:
            seen.add(resolved)
            resolved_paths.append(resolved)

    if not resolved_paths:
        raise DocumentationSelectionError(
            "Select at least one documentation file to verify."
        )

    return resolved_paths
