"""Display-safe repository labels.

The label is derived from the repository's folder name. It must never expose
parent directories, a drive-relative path, or the full machine path in output
that a person can read (UI, history, logs, CLI).
"""
from __future__ import annotations

from pathlib import Path
from typing import Union

_MAX_LABEL_LENGTH = 80


def display_label_for_repository(
    repository_path: Union[str, Path],
) -> str:
    """Return a display-only label derived from a repository path.

    Both POSIX (``/``) and Windows (``\\``) separators are recognized regardless
    of the host platform. Drive prefixes and empty components are discarded, so
    a root such as ``/`` or ``C:\\`` falls back to ``project``.
    """

    text = str(repository_path).replace("\\", "/")

    parts = [
        part
        for part in text.split("/")
        if part and not _is_drive_prefix(part)
    ]

    if not parts:
        return "project"

    label = " ".join(parts[-1].split())

    if not label or label in {".", ".."}:
        return "project"

    return label[:_MAX_LABEL_LENGTH]


def _is_drive_prefix(part: str) -> bool:
    return len(part) == 2 and part[0].isalpha() and part[1] == ":"
