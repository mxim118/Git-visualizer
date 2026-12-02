"""Unit-тесты подготовки Partial Stage в ChangesService (FR-DIFF-08)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from git_visualizer.application.services.changes_service import ChangesService
from git_visualizer.application.services.diff_service import DEFAULT_MAX_DIFF_CHARS
from git_visualizer.domain.enums import DiffLineType, DiffSource, FileChangeType
from git_visualizer.domain.models import (
    ChangedFile,
    Diff,
    DiffHunk,
    DiffLine,
    FileDiff,
    Repository,
)
from git_visualizer.domain.models.diff import (
    UNSUPPORTED_BINARY,
    UNSUPPORTED_DELETED,
    UNSUPPORTED_RENAME_OR_COPY,
    UNSUPPORTED_SUBMODULE,
    UNSUPPORTED_TRUNCATED,
    UNSUPPORTED_TYPE_CHANGED,
    UNSUPPORTED_UNBORN,
    UNSUPPORTED_UNMERGED,
    UNSUPPORTED_UNTRACKED,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError

H = "3" * 40
REPOSITORY = Repository(
    path=Path("repo"), name="repo", current_branch="main", head_commit=H
)
UNBORN_REPOSITORY = Repository(
    path=Path("repo"), name="repo", current_branch="main", head_commit=None
)


def make_file_diff(
    *,
    source: DiffSource = DiffSource.UNSTAGED,
    supported: bool = True,
    reason: str | None = None,
) -> FileDiff:
    if not supported:
        return FileDiff(
            path="file.txt",
            source=source,
            hunks=(),
            source_fingerprint="fingerprint",
            is_supported_for_partial=False,
            unsupported_reason=reason,
        )
    hunk = DiffHunk(
        old_start=1,
        old_count=1,
        new_start=1,
        new_count=1,
        header="@@ -1 +1 @@",
        lines=(
            DiffLine(
                kind=DiffLineType.DELETION,
                content="old",
                old_line_number=1,
                new_line_number=None,
            ),
            DiffLine(
                kind=DiffLineType.ADDITION,
                content="new",
                old_line_number=None,
                new_line_number=1,
            ),
        ),
        raw_lines=("-old", "+new"),
    )
    return FileDiff(
        path="file.txt",
        source=source,
        hunks=(hunk,),
        source_fingerprint="fingerprint",
        is_supported_for_partial=True,
        header_lines=(
            "diff --git a/file.txt b/file.txt",
            "--- a/file.txt",
            "+++ b/file.txt",
        ),
    )


def make_diff(partial: FileDiff, *, text: str = "diff") -> Diff:
    return Diff(path="file.txt", text=text, partial=partial)


class FakeGit:
    def __init__(
        self,
        diff: Diff | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self.diff = diff
        self.error = error
        self.calls: list[dict[str, object]] = []

    def get_worktree_partial_diff(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        assert self.diff is not None
        return self.diff


def build_service(git: FakeGit, *, max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS):
    return ChangesService(lambda path: git, max_diff_chars=max_diff_chars)


def test_partial_diff_passes_request_and_keeps_supported_structure() -> None:
    partial = make_file_diff()
    git = FakeGit(make_diff(partial))
    changed_file = ChangedFile(
        path="file.txt", unstaged_change=FileChangeType.MODIFIED
    )

    result = build_service(git, max_diff_chars=123).get_partial_file_diff(
        REPOSITORY, changed_file, staged=False
    )

    assert git.calls == [{"path": "file.txt", "staged": False, "max_chars": 123}]
    assert result.partial is partial


def test_untracked_file_is_reported_without_raising() -> None:
    git = FakeGit(make_diff(make_file_diff(supported=False, reason="empty")))
    changed_file = ChangedFile(path="file.txt", is_untracked=True)

    result = build_service(git).get_partial_file_diff(
        REPOSITORY, changed_file, staged=False
    )

    assert result.partial is not None
    assert result.partial.is_supported_for_partial is False
    assert result.partial.unsupported_reason == UNSUPPORTED_UNTRACKED
    assert result.partial.hunks == ()


def test_unmerged_file_is_reported_as_unmerged() -> None:
    git = FakeGit(make_diff(make_file_diff(supported=False, reason="ambiguous")))
    changed_file = ChangedFile(path="file.txt", is_conflicted=True)

    result = build_service(git).get_partial_file_diff(
        REPOSITORY, changed_file, staged=False
    )

    assert result.partial is not None
    assert result.partial.unsupported_reason == UNSUPPORTED_UNMERGED


@pytest.mark.parametrize(
    ("changed_file", "staged", "reason"),
    [
        (
            ChangedFile(
                path="file.txt", unstaged_change=FileChangeType.DELETED
            ),
            False,
            UNSUPPORTED_DELETED,
        ),
        (
            ChangedFile(
                path="file.txt", unstaged_change=FileChangeType.RENAMED
            ),
            False,
            UNSUPPORTED_RENAME_OR_COPY,
        ),
        (
            ChangedFile(path="file.txt", old_path="old.txt",
                        unstaged_change=FileChangeType.MODIFIED),
            False,
            UNSUPPORTED_RENAME_OR_COPY,
        ),
        (
            ChangedFile(
                path="file.txt", unstaged_change=FileChangeType.TYPE_CHANGED
            ),
            False,
            UNSUPPORTED_TYPE_CHANGED,
        ),
        (
            ChangedFile(
                path="file.txt", staged_change=FileChangeType.DELETED
            ),
            True,
            UNSUPPORTED_DELETED,
        ),
        (
            ChangedFile(
                path="file.txt", staged_change=FileChangeType.COPIED
            ),
            True,
            UNSUPPORTED_RENAME_OR_COPY,
        ),
        (
            ChangedFile(
                path="file.txt", staged_change=FileChangeType.TYPE_CHANGED
            ),
            True,
            UNSUPPORTED_TYPE_CHANGED,
        ),
    ],
)
def test_state_reason_overrides_structural_diff(
    changed_file: ChangedFile, staged: bool, reason: str
) -> None:
    git = FakeGit(make_diff(make_file_diff(supported=False, reason="empty")))

    result = build_service(git).get_partial_file_diff(
        REPOSITORY, changed_file, staged=staged
    )

    assert result.partial is not None
    assert result.partial.is_supported_for_partial is False
    assert result.partial.unsupported_reason == reason
    assert result.partial.hunks == ()


def test_partial_unstage_in_unborn_repository_is_disabled() -> None:
    git = FakeGit(make_diff(make_file_diff(source=DiffSource.STAGED)))
    changed_file = ChangedFile(
        path="file.txt", staged_change=FileChangeType.ADDED
    )

    result = build_service(git).get_partial_file_diff(
        UNBORN_REPOSITORY, changed_file, staged=True
    )

    assert result.partial is not None
    assert result.partial.is_supported_for_partial is False
    assert result.partial.unsupported_reason == UNSUPPORTED_UNBORN


@pytest.mark.parametrize(
    "reason", (UNSUPPORTED_BINARY, UNSUPPORTED_TRUNCATED)
)
def test_binary_and_truncated_reasons_are_not_replaced(reason: str) -> None:
    git = FakeGit(make_diff(make_file_diff(supported=False, reason=reason)))
    changed_file = ChangedFile(
        path="file.txt", is_untracked=True
    )

    result = build_service(git).get_partial_file_diff(
        REPOSITORY, changed_file, staged=False
    )

    assert result.partial is not None
    assert result.partial.unsupported_reason == reason


def test_submodule_reason_is_not_replaced_by_type_change() -> None:
    git = FakeGit(
        make_diff(
            make_file_diff(supported=False, reason=UNSUPPORTED_SUBMODULE)
        )
    )
    changed_file = ChangedFile(
        path="sub", unstaged_change=FileChangeType.TYPE_CHANGED
    )

    result = build_service(git).get_partial_file_diff(
        REPOSITORY, changed_file, staged=False
    )

    assert result.partial is not None
    assert result.partial.unsupported_reason == UNSUPPORTED_SUBMODULE


def test_text_and_structure_are_returned_together() -> None:
    partial = make_file_diff()
    git = FakeGit(make_diff(partial, text="full diff text"))
    changed_file = ChangedFile(
        path="file.txt", unstaged_change=FileChangeType.MODIFIED
    )

    result = build_service(git).get_partial_file_diff(
        REPOSITORY, changed_file, staged=False
    )

    assert result.text == "full diff text"
    assert result.partial is partial
    assert len(result.partial.hunks) == 1


@pytest.mark.parametrize(
    ("changed_file", "staged"),
    [
        (
            ChangedFile(
                path="only-unstaged.txt",
                unstaged_change=FileChangeType.MODIFIED,
            ),
            True,
        ),
        (ChangedFile(path="clean.txt"), False),
        (ChangedFile(path="untracked.txt", is_untracked=True), True),
    ],
)
def test_invalid_section_is_rejected_before_git(
    changed_file: ChangedFile, staged: bool
) -> None:
    git = FakeGit()

    with pytest.raises(ValueError):
        build_service(git).get_partial_file_diff(
            REPOSITORY, changed_file, staged=staged
        )

    assert git.calls == []


def test_git_errors_are_propagated() -> None:
    error = GitCommandError(128, command=("git", "diff"))
    git = FakeGit(error=error)
    changed_file = ChangedFile(
        path="file.txt", unstaged_change=FileChangeType.MODIFIED
    )

    with pytest.raises(GitCommandError) as raised:
        build_service(git).get_partial_file_diff(
            REPOSITORY, changed_file, staged=False
        )

    assert raised.value is error


def test_state_override_does_not_mutate_the_source_diff() -> None:
    partial = make_file_diff()
    original = make_diff(partial)
    git = FakeGit(original)
    changed_file = ChangedFile(path="file.txt", is_conflicted=True)

    build_service(git).get_partial_file_diff(
        REPOSITORY, changed_file, staged=False
    )

    assert original.partial is partial
    assert partial.is_supported_for_partial is True


def test_replace_is_not_needed_for_supported_state() -> None:
    # Явная проверка, что supported diff не копируется без причины.
    partial = make_file_diff()
    result = build_service(FakeGit(make_diff(partial))).get_partial_file_diff(
        REPOSITORY,
        ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),
        staged=False,
    )

    assert result.partial is partial
    assert replace(result.partial, unsupported_reason=None) is not None
