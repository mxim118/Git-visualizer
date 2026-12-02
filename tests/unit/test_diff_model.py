"""Unit-тесты доменных моделей diff и отпечатка источника."""

import pytest

from git_visualizer.domain.enums import (
    DiffLineType,
    DiffSource,
    PatchDirection,
)
from git_visualizer.domain.models import Diff, DiffHunk, DiffLine, FileDiff
from git_visualizer.domain.models.diff import (
    UNSUPPORTED_BINARY,
    compute_source_fingerprint,
)


def _line(content: str = "line") -> DiffLine:
    return DiffLine(
        kind=DiffLineType.CONTEXT,
        content=content,
        old_line_number=1,
        new_line_number=1,
    )


def _hunk() -> DiffHunk:
    return DiffHunk(
        old_start=1,
        old_count=1,
        new_start=1,
        new_count=1,
        header="@@ -1 +1 @@",
        lines=(_line(),),
        raw_lines=(" line",),
    )


def test_existing_diff_interface_is_unchanged_and_partial_is_optional() -> None:
    diff = Diff(path="file.txt", text="@@ -1 +1 @@")

    assert diff.path == "file.txt"
    assert diff.text == "@@ -1 +1 @@"
    assert diff.old_path is None
    assert diff.is_binary is False
    assert diff.is_truncated is False
    assert diff.base_commit_hash is None
    assert diff.partial is None


def test_diff_line_enum_names_and_values() -> None:
    assert DiffLineType.CONTEXT.value == "context"
    assert DiffLineType.ADDITION.value == "addition"
    assert DiffLineType.DELETION.value == "deletion"
    assert DiffSource.STAGED.value == "staged"
    assert DiffSource.UNSTAGED.value == "unstaged"
    assert PatchDirection.STAGE.value == "stage"
    assert PatchDirection.UNSTAGE.value == "unstage"


def test_supported_file_diff_keeps_headers_and_hunks() -> None:
    file_diff = FileDiff(
        path="file.txt",
        source=DiffSource.UNSTAGED,
        hunks=(_hunk(),),
        source_fingerprint="fingerprint",
        is_supported_for_partial=True,
        header_lines=(
            "diff --git a/file.txt b/file.txt",
            "--- a/file.txt",
            "+++ b/file.txt",
        ),
    )

    assert file_diff.unsupported_reason is None
    assert file_diff.hunks[0].lines[0].kind is DiffLineType.CONTEXT


def test_supported_file_diff_without_hunks_is_rejected() -> None:
    with pytest.raises(ValueError):
        FileDiff(
            path="file.txt",
            source=DiffSource.UNSTAGED,
            hunks=(),
            source_fingerprint="fingerprint",
            is_supported_for_partial=True,
            header_lines=("diff --git a/file.txt b/file.txt",),
        )


def test_supported_file_diff_without_headers_is_rejected() -> None:
    with pytest.raises(ValueError):
        FileDiff(
            path="file.txt",
            source=DiffSource.UNSTAGED,
            hunks=(_hunk(),),
            source_fingerprint="fingerprint",
            is_supported_for_partial=True,
        )


def test_unsupported_file_diff_requires_reason() -> None:
    with pytest.raises(ValueError):
        FileDiff(
            path="file.txt",
            source=DiffSource.UNSTAGED,
            hunks=(),
            source_fingerprint="fingerprint",
            is_supported_for_partial=False,
        )


def test_supported_file_diff_rejects_unsupported_reason() -> None:
    with pytest.raises(ValueError):
        FileDiff(
            path="file.txt",
            source=DiffSource.UNSTAGED,
            hunks=(_hunk(),),
            source_fingerprint="fingerprint",
            is_supported_for_partial=True,
            unsupported_reason=UNSUPPORTED_BINARY,
            header_lines=("diff --git a/file.txt b/file.txt",),
        )


def test_fingerprint_is_stable_and_depends_on_request_and_full_text() -> None:
    first = compute_source_fingerprint(
        path="файл.txt", source=DiffSource.UNSTAGED, text="full diff\n"
    )

    assert first == compute_source_fingerprint(
        path="файл.txt", source=DiffSource.UNSTAGED, text="full diff\n"
    )
    assert first != compute_source_fingerprint(
        path="другой.txt", source=DiffSource.UNSTAGED, text="full diff\n"
    )
    assert first != compute_source_fingerprint(
        path="файл.txt", source=DiffSource.STAGED, text="full diff\n"
    )
    assert first != compute_source_fingerprint(
        path="файл.txt", source=DiffSource.UNSTAGED, text="full diff"
    )
