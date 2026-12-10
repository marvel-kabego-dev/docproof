from pathlib import Path

import pytest

from app.verification.documentation_sources import (
    DocumentationSelectionError,
    resolve_documentation_paths,
)


def test_resolves_selected_repository_relative_paths(tmp_path: Path):
    (tmp_path / "README.md").write_text("Project docs", encoding="utf-8")
    (tmp_path / "guide.rst").write_text("Guide", encoding="utf-8")

    result = resolve_documentation_paths(
        tmp_path,
        ["README.md", "./README.md", "guide.rst"],
    )

    assert result == [tmp_path / "README.md", tmp_path / "guide.rst"]


def test_rejects_absolute_documentation_paths(tmp_path: Path):
    with pytest.raises(DocumentationSelectionError, match="must be relative"):
        resolve_documentation_paths(tmp_path, [str(tmp_path / "README.md")])


@pytest.mark.parametrize(
    ("documentation", "message"),
    [
        ([], "at least one"),
        (["missing.md"], "does not exist"),
        (["../outside.md"], "escapes the repository"),
        (["notes.pdf"], "Unsupported documentation file type"),
        (["invalid\0.md"], "Invalid documentation path"),
    ],
)
def test_rejects_invalid_documentation_paths(
    tmp_path: Path,
    documentation: list[str],
    message: str,
):
    with pytest.raises(DocumentationSelectionError, match=message):
        resolve_documentation_paths(tmp_path, documentation)


def test_uses_default_discovery_when_no_selection_is_provided(tmp_path: Path):
    assert resolve_documentation_paths(tmp_path, None) is None
