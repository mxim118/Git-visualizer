"""Unit-тесты сценариев Stash в ChangesService (без реального Git)."""

from __future__ import annotations

from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    STASH_UNSUPPORTED_UNBORN,
    STASH_UNSUPPORTED_UNMERGED,
    InvalidStashMessageError,
    StashApplyConflictError,
    StashEmptyError,
    StashNotFoundError,
    StashUnsupportedStateError,
    StashWorktreeNotCleanError,
)
from git_visualizer.application.services.changes_service import (
    ChangesService,
    StashPopResult,
    normalize_stash_message,
)
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import ChangedFile, Repository, StashEntry
from git_visualizer.infrastructure.git.git_errors import GitCommandError

HASH = "1" * 40
HASH_A = "2" * 40
HASH_B = "3" * 40
REPOSITORY = Repository(
    path=Path("repo"), name="repo", current_branch="main", head_commit=HASH
)


def entry(
    selector: str = "stash@{0}",
    commit_hash: str = HASH_A,
    message: str = "On main: work",
) -> StashEntry:
    return StashEntry(selector=selector, commit_hash=commit_hash, message=message)


class FakeGit:
    def __init__(
        self,
        *,
        head: str | None = HASH,
        status: tuple[ChangedFile, ...] = (),
        stashes: tuple[StashEntry, ...] = (),
        parents: tuple[str, ...] = (),
        status_error: BaseException | None = None,
        apply_error: BaseException | None = None,
        pop_error: BaseException | None = None,
        drop_error: BaseException | None = None,
        show_error: BaseException | None = None,
        status_sequence: tuple[tuple[ChangedFile, ...], ...] = (),
    ) -> None:
        self.head = head
        self.status = status
        self.status_sequence = list(status_sequence)
        self.stashes = stashes
        self.parents = parents
        self.status_error = status_error
        self.apply_error = apply_error
        self.pop_error = pop_error
        self.drop_error = drop_error
        self.show_error = show_error
        self.push_calls: list[str] = []
        self.apply_calls: list[str] = []
        self.pop_calls: list[str] = []
        self.drop_calls: list[str] = []
        self.show_calls: list[tuple[str, bool]] = []
        self.untracked_calls: list[tuple[str, bool]] = []
        self.parent_calls: list[str] = []
        self.status_calls = 0
        self.head_calls = 0

    def get_head_commit(self) -> str | None:
        self.head_calls += 1
        return self.head

    def get_status(self):
        self.status_calls += 1
        if self.status_error is not None:
            raise self.status_error
        if self.status_sequence:
            return self.status_sequence.pop(0)
        return self.status

    def get_stashes(self):
        return self.stashes

    def push_stash(self, message: str) -> None:
        self.push_calls.append(message)
        if self.status:
            self.status = ()

    def get_stash_show(self, selector: str, *, patch: bool) -> str:
        self.show_calls.append((selector, patch))
        if self.show_error is not None:
            raise self.show_error
        return "tracked stat\n" if not patch else "+tracked change\n"

    def get_stash_parents(self, commit_hash: str) -> tuple[str, ...]:
        self.parent_calls.append(commit_hash)
        return self.parents

    def get_stash_untracked_show(self, commit_hash: str, *, patch: bool) -> str:
        self.untracked_calls.append((commit_hash, patch))
        return "untracked stat\n" if not patch else "+untracked content\n"

    def apply_stash(self, selector: str) -> None:
        self.apply_calls.append(selector)
        if self.apply_error is not None:
            raise self.apply_error

    def pop_stash(self, selector: str) -> None:
        self.pop_calls.append(selector)
        if self.pop_error is not None:
            raise self.pop_error

    def drop_stash(self, selector: str) -> None:
        self.drop_calls.append(selector)
        if self.drop_error is not None:
            raise self.drop_error


def build_service(git: FakeGit, *, max_diff_chars: int = 200_000) -> ChangesService:
    return ChangesService(lambda path: git, max_diff_chars=max_diff_chars)


def modified() -> ChangedFile:
    return ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)


# --- Create ---


def test_create_saves_trimmed_message() -> None:
    current = entry()
    git = FakeGit(status=(modified(),), stashes=(current,))

    result = build_service(git).create_stash(REPOSITORY, "  my work  ")

    assert result is None
    assert git.push_calls == ["my work"]
    # Список после создания перечитывает вызывающий отдельно.
    assert git.get_stashes() == (current,)
    # Статус проверен до сохранения, HEAD существует.
    assert git.head_calls == 1
    assert git.status_calls == 1


@pytest.mark.parametrize("message", ["", "   ", "a\nb", "a\rb", "bad\x00message"])
def test_create_rejects_invalid_message_before_git(message: str) -> None:
    git = FakeGit(status=(modified(),))

    with pytest.raises(InvalidStashMessageError):
        build_service(git).create_stash(REPOSITORY, message)

    assert git.push_calls == []
    assert git.head_calls == 0


def test_create_in_unborn_repository_is_rejected() -> None:
    git = FakeGit(head=None, status=(modified(),))

    with pytest.raises(StashUnsupportedStateError) as raised:
        build_service(git).create_stash(REPOSITORY, "work")

    assert raised.value.reason == STASH_UNSUPPORTED_UNBORN
    assert git.push_calls == []
    assert git.status_calls == 0


def test_create_in_unmerged_state_is_rejected() -> None:
    conflicted = ChangedFile(path="conflict.txt", is_conflicted=True)
    git = FakeGit(status=(conflicted,))

    with pytest.raises(StashUnsupportedStateError) as raised:
        build_service(git).create_stash(REPOSITORY, "work")

    assert raised.value.reason == STASH_UNSUPPORTED_UNMERGED
    assert git.push_calls == []


def test_create_without_changes_is_rejected() -> None:
    git = FakeGit(status=())

    with pytest.raises(StashEmptyError):
        build_service(git).create_stash(REPOSITORY, "work")

    assert git.push_calls == []


# --- Apply / Pop ---


def test_apply_uses_fresh_selector_found_by_commit_hash() -> None:
    captured = entry(selector="stash@{0}", commit_hash=HASH_B)
    git = FakeGit(
        status=(),
        stashes=(
            entry(selector="stash@{0}", commit_hash=HASH_A),
            entry(selector="stash@{1}", commit_hash=HASH_B),
        ),
    )

    build_service(git).apply_stash(REPOSITORY, captured)

    assert git.apply_calls == ["stash@{1}"]
    # Apply не удаляет запись: никакого drop не выполняется.
    assert git.drop_calls == []


def test_apply_missing_entry_is_rejected_before_git_action() -> None:
    git = FakeGit(status=(), stashes=(entry(commit_hash=HASH_A),))

    with pytest.raises(StashNotFoundError):
        build_service(git).apply_stash(
            REPOSITORY, entry(selector="stash@{5}", commit_hash="9" * 40)
        )

    assert git.apply_calls == []


def test_apply_requires_clean_worktree() -> None:
    git = FakeGit(status=(modified(),), stashes=(entry(commit_hash=HASH_A),))

    with pytest.raises(StashWorktreeNotCleanError):
        build_service(git).apply_stash(REPOSITORY, entry(commit_hash=HASH_A))

    assert git.apply_calls == []


def test_apply_untracked_file_also_blocks_restore() -> None:
    git = FakeGit(
        status=(ChangedFile(path="new.txt", is_untracked=True),),
        stashes=(entry(commit_hash=HASH_A),),
    )

    with pytest.raises(StashWorktreeNotCleanError):
        build_service(git).apply_stash(REPOSITORY, entry(commit_hash=HASH_A))


def test_apply_conflict_keeps_stash_and_reports_conflict() -> None:
    error = GitCommandError(1, command=("git", "stash", "apply", "--index"))
    conflicted = ChangedFile(path="conflict.txt", is_conflicted=True)
    git = FakeGit(
        status=(),
        stashes=(entry(commit_hash=HASH_A),),
        apply_error=error,
        status_sequence=((), (conflicted,)),
    )

    with pytest.raises(StashApplyConflictError):
        build_service(git).apply_stash(REPOSITORY, entry(commit_hash=HASH_A))

    assert git.apply_calls == ["stash@{0}"]
    assert git.drop_calls == []


def test_apply_non_conflict_error_is_propagated() -> None:
    error = GitCommandError(128, command=("git", "stash", "apply", "--index"))
    git = FakeGit(
        status=(),
        stashes=(entry(commit_hash=HASH_A),),
        apply_error=error,
    )

    with pytest.raises(GitCommandError) as raised:
        build_service(git).apply_stash(REPOSITORY, entry(commit_hash=HASH_A))

    assert raised.value is error


def test_pop_reports_removed_entry_after_success() -> None:
    git = FakeGit(status=(), stashes=(entry(commit_hash=HASH_A),))
    # Pop успешно удаляет запись: свежий список пуст.
    git.pop_stash = lambda selector: (  # type: ignore[method-assign]
        git.pop_calls.append(selector),
        setattr(git, "stashes", ()),
    )
    git.pop_error = None

    result = build_service(git).pop_stash(REPOSITORY, entry(commit_hash=HASH_A))

    assert git.pop_calls == ["stash@{0}"]
    assert isinstance(result, StashPopResult)
    assert result.entry_removed is True


def test_pop_with_entry_still_present_is_partial_success() -> None:
    git = FakeGit(status=(), stashes=(entry(commit_hash=HASH_A),))

    result = build_service(git).pop_stash(REPOSITORY, entry(commit_hash=HASH_A))

    assert git.pop_calls == ["stash@{0}"]
    assert result.entry_removed is False
    # Повторного применения нет.
    assert git.apply_calls == []


def test_pop_conflict_keeps_entry() -> None:
    error = GitCommandError(1, command=("git", "stash", "pop", "--index"))
    conflicted = ChangedFile(path="conflict.txt", is_conflicted=True)
    git = FakeGit(
        status=(),
        stashes=(entry(commit_hash=HASH_A),),
        pop_error=error,
        status_sequence=((), (conflicted,)),
    )

    with pytest.raises(StashApplyConflictError):
        build_service(git).pop_stash(REPOSITORY, entry(commit_hash=HASH_A))

    assert git.pop_calls == ["stash@{0}"]
    assert git.stashes == (entry(commit_hash=HASH_A),)


def test_pop_requires_clean_worktree() -> None:
    git = FakeGit(status=(modified(),), stashes=(entry(commit_hash=HASH_A),))

    with pytest.raises(StashWorktreeNotCleanError):
        build_service(git).pop_stash(REPOSITORY, entry(commit_hash=HASH_A))

    assert git.pop_calls == []


# --- Drop ---


def test_drop_uses_fresh_selector_and_does_not_touch_worktree() -> None:
    captured = entry(selector="stash@{0}", commit_hash=HASH_B)
    git = FakeGit(
        status=(),
        stashes=(
            entry(selector="stash@{0}", commit_hash=HASH_A),
            entry(selector="stash@{1}", commit_hash=HASH_B),
        ),
    )

    build_service(git).drop_stash(REPOSITORY, captured)

    assert git.drop_calls == ["stash@{1}"]
    # Drop не должен проверять/менять рабочую директорию и индекс.
    assert git.status_calls == 0
    assert git.apply_calls == []


def test_drop_missing_entry_is_rejected() -> None:
    git = FakeGit(status=(), stashes=())

    with pytest.raises(StashNotFoundError):
        build_service(git).drop_stash(REPOSITORY, entry(commit_hash=HASH_A))

    assert git.drop_calls == []


# --- Show ---


def test_content_without_third_parent_shows_only_tracked_part() -> None:
    git = FakeGit(
        stashes=(entry(commit_hash=HASH_A),),
        parents=(HASH_A, HASH, "5" * 40),
    )

    diff = build_service(git).get_stash_content(
        REPOSITORY, entry(commit_hash=HASH_A)
    )

    assert diff.path == "stash@{0}"
    assert diff.is_truncated is False
    assert "Отслеживаемые изменения" in diff.text
    assert "tracked stat" in diff.text
    assert "+tracked change" in diff.text
    assert "Неотслеживаемые файлы" not in diff.text
    assert git.untracked_calls == []
    assert git.parent_calls == [HASH_A]


def test_content_with_third_parent_includes_untracked_part() -> None:
    git = FakeGit(
        stashes=(entry(selector="stash@{2}", commit_hash=HASH_A),),
        parents=(HASH_A, HASH, "5" * 40, "6" * 40),
    )

    diff = build_service(git).get_stash_content(
        REPOSITORY, entry(commit_hash=HASH_A)
    )

    assert "Неотслеживаемые файлы" in diff.text
    assert "untracked stat" in diff.text
    assert "+untracked content" in diff.text
    assert git.untracked_calls == [
        (HASH_A, False),
        (HASH_A, True),
    ]
    # Все команды используют свежий selector из списка.
    assert {selector for selector, _ in git.show_calls} == {"stash@{2}"}


def test_content_uses_stale_entry_only_by_hash() -> None:
    captured = entry(selector="stash@{0}", commit_hash=HASH_B)
    git = FakeGit(
        stashes=(
            entry(selector="stash@{0}", commit_hash=HASH_A),
            entry(selector="stash@{1}", commit_hash=HASH_B),
        ),
        parents=(HASH_B, HASH, "5" * 40),
    )

    build_service(git).get_stash_content(REPOSITORY, captured)

    assert {selector for selector, _ in git.show_calls} == {"stash@{1}"}


def test_content_missing_entry_is_rejected() -> None:
    git = FakeGit(stashes=())

    with pytest.raises(StashNotFoundError):
        build_service(git).get_stash_content(
            REPOSITORY, entry(commit_hash=HASH_A)
        )

    assert git.show_calls == []


def test_content_is_truncated_to_the_shared_limit() -> None:
    git = FakeGit(stashes=(entry(commit_hash=HASH_A),), parents=(HASH_A, HASH))
    git.get_stash_show = lambda selector, *, patch: (  # type: ignore[method-assign]
        "stat\n" if not patch else "x" * 500
    )

    diff = build_service(git, max_diff_chars=80).get_stash_content(
        REPOSITORY, entry(commit_hash=HASH_A)
    )

    assert diff.is_truncated is True
    assert len(diff.text) <= 80


# --- Message normalization ---


def test_normalize_stash_message_strips_outer_whitespace() -> None:
    assert normalize_stash_message("  work  ") == "work"
