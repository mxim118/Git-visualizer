"""Unit-тесты применения выбранного hunk к индексу (FR-CHANGES-08–10)."""

from __future__ import annotations

from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    PartialDiffStaleError,
    PartialPatchError,
    PartialStageRefreshError,
    PartialStageUnsupportedError,
)
from git_visualizer.application.services.changes_service import ChangesService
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
    UNSUPPORTED_UNBORN,
    UNSUPPORTED_UNTRACKED,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError

HEAD = "3" * 40
REPOSITORY = Repository(
    path=Path("repo"), name="repo", current_branch="main", head_commit=HEAD
)
UNBORN_REPOSITORY = Repository(
    path=Path("repo"), name="repo", current_branch="main", head_commit=None
)


def make_hunk(number: int, *, old: str = "old", new: str = "new") -> DiffHunk:
    return DiffHunk(
        old_start=number,
        old_count=1,
        new_start=number,
        new_count=1,
        header=f"@@ -{number} +{number} @@",
        lines=(
            DiffLine(
                kind=DiffLineType.DELETION,
                content=old,
                old_line_number=number,
                new_line_number=None,
            ),
            DiffLine(
                kind=DiffLineType.ADDITION,
                content=new,
                old_line_number=None,
                new_line_number=number,
            ),
        ),
        raw_lines=(f"-{old}", f"+{new}"),
    )


def make_partial(
    *,
    source: DiffSource = DiffSource.UNSTAGED,
    fingerprint: str = "fingerprint",
    hunks: tuple[DiffHunk, ...] | None = None,
) -> FileDiff:
    return FileDiff(
        path="file.txt",
        source=source,
        hunks=hunks or (make_hunk(1),),
        source_fingerprint=fingerprint,
        is_supported_for_partial=True,
        header_lines=(
            "diff --git a/file.txt b/file.txt",
            "--- a/file.txt",
            "+++ b/file.txt",
        ),
    )


def unsupported_diff(
    reason: str,
    *,
    source: DiffSource = DiffSource.UNSTAGED,
    fingerprint: str = "fingerprint",
) -> Diff:
    return Diff(
        path="file.txt",
        text="",
        partial=FileDiff(
            path="file.txt",
            source=source,
            hunks=(),
            source_fingerprint=fingerprint,
            is_supported_for_partial=False,
            unsupported_reason=reason,
        ),
    )


class FakeGit:
    """Порт с раздельными diff-снимками до и после применения patch."""

    def __init__(
        self,
        *,
        unstaged: Diff | None = None,
        staged: Diff | None = None,
        status: tuple[ChangedFile, ...] = (),
        status_error: BaseException | None = None,
        check_error: BaseException | None = None,
        apply_error: BaseException | None = None,
    ) -> None:
        self.diffs = {False: unstaged, True: staged}
        self.status = status
        self.status_error = status_error
        self.check_error = check_error
        self.apply_error = apply_error
        self.diff_requests: list[tuple[bool, int]] = []
        self.apply_calls: list[dict[str, object]] = []
        self.status_calls = 0

    def get_worktree_partial_diff(self, *, path, staged, max_chars):
        self.diff_requests.append((staged, max_chars))
        diff = self.diffs[staged]
        assert diff is not None
        return diff

    def get_status(self):
        self.status_calls += 1
        if self.status_error is not None:
            raise self.status_error
        return self.status

    def apply_patch_to_index(self, patch, *, reverse, check):
        self.apply_calls.append(
            {"patch": patch, "reverse": reverse, "check": check}
        )
        error = self.check_error if check else self.apply_error
        if error is not None:
            raise error

    def stage_files(self, paths):  # pragma: no cover - проверка запрета fallback
        raise AssertionError("Partial Stage must not fall back to staging a file")


def build_service(git: FakeGit, *, max_diff_chars: int = 200_000) -> ChangesService:
    return ChangesService(lambda path: git, max_diff_chars=max_diff_chars)


def changed_unstaged() -> ChangedFile:
    return ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)


def changed_staged() -> ChangedFile:
    return ChangedFile(path="file.txt", staged_change=FileChangeType.MODIFIED)


def test_stage_hunk_checks_then_applies_the_same_patch() -> None:
    partial = make_partial(hunks=(make_hunk(1), make_hunk(20)))
    git = FakeGit(
        unstaged=Diff(path="file.txt", text="diff", partial=partial),
        staged=Diff(path="file.txt", text="staged"),
        status=(
            ChangedFile(
                path="file.txt",
                staged_change=FileChangeType.MODIFIED,
                unstaged_change=FileChangeType.MODIFIED,
            ),
        ),
    )

    result = build_service(git).stage_hunk(
        REPOSITORY,
        changed_unstaged(),
        hunk_index=1,
        source_fingerprint="fingerprint",
    )

    assert [call["check"] for call in git.apply_calls] == [True, False]
    assert all(call["reverse"] is False for call in git.apply_calls)
    assert git.apply_calls[0]["patch"] == git.apply_calls[1]["patch"]
    patch = str(git.apply_calls[0]["patch"])
    assert "@@ -20 +20 @@" in patch
    assert "@@ -1 +1 @@" not in patch
    assert "+new" in patch
    assert result.direction.value == "stage"
    assert result.hunk_index == 1
    assert result.changes == git.status
    assert result.unstaged_diff is not None
    assert result.staged_diff is not None
    # Первый запрос — свежий diff перед применением, затем оба diff результата.
    assert git.diff_requests == [
        (False, 200_000),
        (False, 200_000),
        (True, 200_000),
    ]


def test_unstage_hunk_uses_reverse_check_then_reverse_apply() -> None:
    partial = make_partial(source=DiffSource.STAGED)
    git = FakeGit(
        staged=Diff(path="file.txt", text="staged", partial=partial),
        unstaged=Diff(path="file.txt", text="unstaged"),
        status=(ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),),
    )

    result = build_service(git).unstage_hunk(
        REPOSITORY,
        changed_staged(),
        hunk_index=0,
        source_fingerprint="fingerprint",
    )

    assert [call["check"] for call in git.apply_calls] == [True, False]
    assert all(call["reverse"] is True for call in git.apply_calls)
    assert result.direction.value == "unstage"
    assert result.staged_diff is None
    assert result.unstaged_diff is not None


def test_unborn_repository_disables_partial_unstage_before_git() -> None:
    git = FakeGit()

    with pytest.raises(PartialStageUnsupportedError) as raised:
        build_service(git).unstage_hunk(
            UNBORN_REPOSITORY,
            ChangedFile(path="file.txt", staged_change=FileChangeType.ADDED),
            hunk_index=0,
            source_fingerprint="fingerprint",
        )

    assert raised.value.reason == UNSUPPORTED_UNBORN
    assert git.diff_requests == []
    assert git.apply_calls == []


def test_stale_fingerprint_stops_before_applying_anything() -> None:
    git = FakeGit(
        unstaged=Diff(
            path="file.txt", text="new diff", partial=make_partial(fingerprint="new")
        )
    )

    with pytest.raises(PartialDiffStaleError):
        build_service(git).stage_hunk(
            REPOSITORY,
            changed_unstaged(),
            hunk_index=0,
            source_fingerprint="old",
        )

    assert git.apply_calls == []


def test_check_failure_is_reported_as_stale_and_never_applied() -> None:
    error = GitCommandError(
        1,
        command=("git", "apply", "--cached", "--check", "--recount", "-"),
        stderr="error: file.txt: patch does not apply\n",
    )
    git = FakeGit(
        unstaged=Diff(path="file.txt", text="diff", partial=make_partial()),
        check_error=error,
    )

    with pytest.raises(PartialDiffStaleError) as raised:
        build_service(git).stage_hunk(
            REPOSITORY,
            changed_unstaged(),
            hunk_index=0,
            source_fingerprint="fingerprint",
        )

    assert raised.value.__cause__ is error
    assert [call["check"] for call in git.apply_calls] == [True]


def test_invalid_patch_is_reported_and_never_applied() -> None:
    error = GitCommandError(
        128,
        command=("git", "apply", "--cached", "--check", "--recount", "-"),
        stderr="error: corrupt patch at <stdin>:4\n",
    )
    git = FakeGit(
        unstaged=Diff(path="file.txt", text="diff", partial=make_partial()),
        check_error=error,
    )

    with pytest.raises(PartialPatchError) as raised:
        build_service(git).stage_hunk(
            REPOSITORY,
            changed_unstaged(),
            hunk_index=0,
            source_fingerprint="fingerprint",
        )

    assert raised.value.__cause__ is error
    assert [call["check"] for call in git.apply_calls] == [True]


def test_apply_failure_after_successful_check_is_not_retried() -> None:
    error = GitCommandError(
        1,
        command=("git", "apply", "--cached", "--recount", "-"),
        stderr="error: file.txt: patch does not apply\n",
    )
    git = FakeGit(
        unstaged=Diff(path="file.txt", text="diff", partial=make_partial()),
        apply_error=error,
    )

    with pytest.raises(PartialDiffStaleError):
        build_service(git).stage_hunk(
            REPOSITORY,
            changed_unstaged(),
            hunk_index=0,
            source_fingerprint="fingerprint",
        )

    assert [call["check"] for call in git.apply_calls] == [True, False]


def test_unsupported_state_is_reported_with_reason() -> None:
    git = FakeGit(unstaged=unsupported_diff(UNSUPPORTED_UNTRACKED))

    with pytest.raises(PartialStageUnsupportedError) as raised:
        build_service(git).stage_hunk(
            REPOSITORY,
            ChangedFile(path="file.txt", is_untracked=True),
            hunk_index=0,
            source_fingerprint="fingerprint",
        )

    assert raised.value.reason == UNSUPPORTED_UNTRACKED
    assert git.apply_calls == []


def test_structural_reason_is_preserved() -> None:
    git = FakeGit(unstaged=unsupported_diff(UNSUPPORTED_BINARY))

    with pytest.raises(PartialStageUnsupportedError) as raised:
        build_service(git).stage_hunk(
            REPOSITORY,
            changed_unstaged(),
            hunk_index=0,
            source_fingerprint="fingerprint",
        )

    assert raised.value.reason == UNSUPPORTED_BINARY


def test_out_of_range_hunk_is_rejected_before_git_apply() -> None:
    git = FakeGit(
        unstaged=Diff(path="file.txt", text="diff", partial=make_partial())
    )

    with pytest.raises(PartialPatchError):
        build_service(git).stage_hunk(
            REPOSITORY,
            changed_unstaged(),
            hunk_index=5,
            source_fingerprint="fingerprint",
        )

    assert git.apply_calls == []


def test_refresh_failure_after_apply_is_not_retried() -> None:
    git = FakeGit(
        unstaged=Diff(path="file.txt", text="diff", partial=make_partial()),
        status_error=GitCommandError(128, command=("git", "status")),
    )

    with pytest.raises(PartialStageRefreshError):
        build_service(git).stage_hunk(
            REPOSITORY,
            changed_unstaged(),
            hunk_index=0,
            source_fingerprint="fingerprint",
        )

    assert [call["check"] for call in git.apply_calls] == [True, False]


def test_result_reads_only_sections_present_after_operation() -> None:
    git = FakeGit(
        unstaged=Diff(path="file.txt", text="diff", partial=make_partial()),
        staged=Diff(path="file.txt", text="staged", partial=make_partial(
            source=DiffSource.STAGED
        )),
        status=(
            ChangedFile(path="file.txt", staged_change=FileChangeType.MODIFIED),
        ),
    )

    result = build_service(git).stage_hunk(
        REPOSITORY,
        changed_unstaged(),
        hunk_index=0,
        source_fingerprint="fingerprint",
    )

    assert result.unstaged_diff is None
    assert result.staged_diff is not None
    assert git.diff_requests == [(False, 200_000), (True, 200_000)]
