"""Integration-тесты Stash на временных Git-репозиториях (FR-STASH-01–06)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    STASH_UNSUPPORTED_UNBORN,
    StashApplyConflictError,
    StashEmptyError,
    StashNotFoundError,
    StashUnsupportedStateError,
    StashWorktreeNotCleanError,
)
from git_visualizer.application.services.changes_service import ChangesService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import Repository, StashEntry
from git_visualizer.infrastructure.git.git_errors import GitCommandError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


def make_factory():
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def load(path: Path) -> tuple[Repository, ChangesService]:
    factory = make_factory()
    repository = RepositoryService(factory).open_repository(path)
    return repository, ChangesService(factory)


def configure_identity(git: Git, path: Path) -> None:
    """Stash создаёт коммиты: без identity Git отказывает до сохранения."""
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")


def commit(git: Git, path: Path, message: str) -> None:
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", message)


def stash_list(git: Git, path: Path) -> list[str]:
    output = git(path, "stash", "list")
    return [line for line in output.splitlines() if line]


def create(
    service: ChangesService, repository: Repository, message: str = "work"
) -> StashEntry:
    service.create_stash(repository, message)
    entries = service.get_stashes(repository)
    assert entries
    return entries[0]


# --- Create ---


def test_create_includes_staged_unstaged_untracked_but_not_ignored(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-create", commits=1)
    configure_identity(git, path)
    (path / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    commit(git, path, "add gitignore")

    (path / "file0.txt").write_text("unstaged change\n", encoding="utf-8")
    (path / "staged.txt").write_text("staged change\n", encoding="utf-8")
    git(path, "add", "--", "staged.txt")
    (path / "untracked файл.txt").write_text("untracked\n", encoding="utf-8")
    (path / "ignored.txt").write_text("do not stash\n", encoding="utf-8")

    repository, service = load(path)
    assert service.get_status(repository)
    service.create_stash(repository, "  моя работа  ")
    entries = service.get_stashes(repository)

    assert len(entries) == 1
    saved = entries[0]
    assert saved.selector == "stash@{0}"
    assert saved.message.endswith(": моя работа")
    assert saved.created_at is not None
    assert saved.created_at.tzinfo is not None

    # Рабочая директория и индекс чисты; ignored-файл не тронут.
    assert service.get_status(repository) == ()
    assert (path / "ignored.txt").read_text(encoding="utf-8") == "do not stash\n"

    # Ignored-файл не попал в untracked-снимок stash, untracked — попал.
    untracked_tree = git(
        path,
        "-c",
        "core.quotePath=false",
        "ls-tree",
        "-r",
        "--name-only",
        "refs/stash^3",
    )
    assert "untracked файл.txt" in untracked_tree
    assert "ignored.txt" not in untracked_tree

    content = service.get_stash_content(repository, saved)
    assert "file0.txt" in content.text
    assert "+unstaged change" in content.text
    assert "staged.txt" in content.text
    assert "+staged change" in content.text
    assert "untracked файл.txt" in content.text
    assert "+untracked" in content.text
    assert "do not stash" not in content.text


def test_create_rejects_empty_worktree(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("stash-empty", commits=1)
    configure_identity(git, path)
    repository, service = load(path)

    with pytest.raises(StashEmptyError):
        service.create_stash(repository, "work")

    assert stash_list(git, path) == []


def test_create_is_unavailable_in_unborn_repository(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-unborn", commits=0)
    configure_identity(git, path)
    (path / "first.txt").write_text("first\n", encoding="utf-8")
    git(path, "add", "--", "first.txt")
    repository, service = load(path)
    assert repository.is_unborn

    with pytest.raises(StashUnsupportedStateError) as raised:
        service.create_stash(repository, "work")

    assert raised.value.reason == STASH_UNSUPPORTED_UNBORN
    assert stash_list(git, path) == []
    # Git не запускался: staged-файл остался в индексе.
    assert service.get_status(repository)[0].staged_change is FileChangeType.ADDED


def test_create_is_unavailable_with_unmerged_files(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-unmerged", commits=0)
    configure_identity(git, path)
    file = path / "conflict.txt"
    file.write_text("base\n", encoding="utf-8")
    commit(git, path, "base")
    git(path, "switch", "-q", "-c", "feature")
    file.write_text("feature\n", encoding="utf-8")
    commit(git, path, "feature")
    git(path, "switch", "-q", "main")
    file.write_text("main\n", encoding="utf-8")
    commit(git, path, "main")
    with pytest.raises(GitCommandError):
        git(path, "merge", "feature")

    repository, service = load(path)
    assert service.get_status(repository)[0].is_conflicted

    with pytest.raises(StashUnsupportedStateError) as raised:
        service.create_stash(repository, "work")

    assert raised.value.reason == "unmerged"
    assert stash_list(git, path) == []


# --- Show ---


def test_show_reports_tracked_and_third_parent_untracked(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-show", commits=1)
    configure_identity(git, path)
    (path / "file0.txt").write_text("tracked change\n", encoding="utf-8")
    (path / "untracked.txt").write_text("untracked content\n", encoding="utf-8")

    repository, service = load(path)
    saved = create(service, repository, "show me")
    before_status = git(path, "status", "--porcelain")

    content = service.get_stash_content(repository, saved)

    assert "Отслеживаемые изменения" in content.text
    assert "+tracked change" in content.text
    assert "Неотслеживаемые файлы" in content.text
    assert "+untracked content" in content.text
    assert content.is_truncated is False
    # Просмотр не меняет index/worktree.
    assert git(path, "status", "--porcelain") == before_status == ""
    assert (path / "file0.txt").read_text(encoding="utf-8") == "0\n"


def test_show_tracked_only_stash_has_no_untracked_section(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-show-tracked", commits=1)
    configure_identity(git, path)
    (path / "file0.txt").write_text("tracked change\n", encoding="utf-8")
    # Обычный stash без --include-untracked: третьего родителя нет.
    git(path, "stash", "push", "--message", "tracked only")

    repository, service = load(path)
    entries = service.get_stashes(repository)
    assert len(entries) == 1

    content = service.get_stash_content(repository, entries[0])

    assert "+tracked change" in content.text
    assert "Неотслеживаемые файлы" not in content.text
    parents = git(path, "rev-list", "--parents", "-n", "1", "refs/stash").split()
    assert len(parents) == 3


# --- Apply / Pop ---


def test_apply_restores_index_and_worktree_and_keeps_entry(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-apply", commits=0)
    configure_identity(git, path)
    file = path / "base.txt"
    file.write_text("base\n", encoding="utf-8")
    commit(git, path, "base")
    file.write_text("staged version\n", encoding="utf-8")
    git(path, "add", "--", "base.txt")
    file.write_text("worktree version\n", encoding="utf-8")
    (path / "untracked.txt").write_text("new file\n", encoding="utf-8")

    repository, service = load(path)
    saved = create(service, repository, "apply me")
    assert service.get_status(repository) == ()

    service.apply_stash(repository, saved)

    changes = {change.path: change for change in service.get_status(repository)}
    assert changes["base.txt"].staged_change is FileChangeType.MODIFIED
    assert changes["base.txt"].unstaged_change is FileChangeType.MODIFIED
    assert changes["untracked.txt"].is_untracked
    assert file.read_text(encoding="utf-8") == "worktree version\n"
    assert (path / "untracked.txt").read_text(encoding="utf-8") == "new file\n"
    staged_diff = git(path, "diff", "--cached", "--", "base.txt")
    assert "+staged version" in staged_diff
    # Apply сохраняет запись.
    assert len(stash_list(git, path)) == 1


def test_pop_removes_entry_after_successful_apply(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-pop", commits=1)
    configure_identity(git, path)
    (path / "file0.txt").write_text("popped content\n", encoding="utf-8")
    repository, service = load(path)
    saved = create(service, repository, "pop me")
    assert len(stash_list(git, path)) == 1

    result = service.pop_stash(repository, saved)

    assert result.entry_removed is True
    assert stash_list(git, path) == []
    assert (path / "file0.txt").read_text(encoding="utf-8") == "popped content\n"
    changes = {change.path: change for change in service.get_status(repository)}
    assert changes["file0.txt"].unstaged_change is FileChangeType.MODIFIED


def test_apply_and_pop_require_clean_worktree(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-clean-gate", commits=1)
    configure_identity(git, path)
    (path / "file0.txt").write_text("saved\n", encoding="utf-8")
    repository, service = load(path)
    saved = create(service, repository, "saved work")

    (path / "dirty.txt").write_text("dirty\n", encoding="utf-8")

    with pytest.raises(StashWorktreeNotCleanError):
        service.apply_stash(repository, saved)
    with pytest.raises(StashWorktreeNotCleanError):
        service.pop_stash(repository, saved)

    assert len(stash_list(git, path)) == 1
    assert (path / "dirty.txt").read_text(encoding="utf-8") == "dirty\n"
    assert (path / "file0.txt").read_text(encoding="utf-8") == "0\n"


# --- Conflict ---


def prepare_conflict_stash(path: Path, git: Git) -> tuple[Repository, ChangesService, StashEntry]:
    file = path / "conflict.txt"
    file.write_text("base\n", encoding="utf-8")
    commit(git, path, "base")
    file.write_text("stashed\n", encoding="utf-8")
    repository, service = load(path)
    saved = create(service, repository, "conflicting work")
    file.write_text("head change\n", encoding="utf-8")
    commit(git, path, "conflicting commit")
    assert service.get_status(repository) == ()
    return repository, service, saved


def test_apply_conflict_keeps_stash_and_shows_unmerged(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-apply-conflict", commits=0)
    configure_identity(git, path)
    repository, service, saved = prepare_conflict_stash(path, git)

    with pytest.raises(StashApplyConflictError):
        service.apply_stash(repository, saved)

    assert len(stash_list(git, path)) == 1
    conflicts = [change for change in service.get_status(repository) if change.is_conflicted]
    assert [change.path for change in conflicts] == ["conflict.txt"]
    assert "<<<<<<<" in (path / "conflict.txt").read_text(encoding="utf-8")


def test_pop_conflict_keeps_stash_and_shows_unmerged(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-pop-conflict", commits=0)
    configure_identity(git, path)
    repository, service, saved = prepare_conflict_stash(path, git)

    with pytest.raises(StashApplyConflictError):
        service.pop_stash(repository, saved)

    assert len(stash_list(git, path)) == 1
    assert any(change.is_conflicted for change in service.get_status(repository))


# --- Stale selector / Drop ---


def test_stale_selector_is_resolved_by_commit_hash(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-stale", commits=1)
    configure_identity(git, path)
    repository, service = load(path)

    (path / "file0.txt").write_text("first stash\n", encoding="utf-8")
    first = create(service, repository, "first")
    # Selector первой записи был stash@{0}; новый stash сдвигает его.
    (path / "other.txt").write_text("second stash\n", encoding="utf-8")
    second = create(service, repository, "second")
    assert first.selector == "stash@{0}"
    assert second.selector == "stash@{0}"
    assert service.get_stashes(repository)[1].commit_hash == first.commit_hash

    service.apply_stash(repository, first)

    # Применена именно первая запись, а не та, на которую теперь указывает
    # сохранённый selector stash@{0}.
    assert (path / "file0.txt").read_text(encoding="utf-8") == "first stash\n"
    assert not (path / "other.txt").exists()
    assert len(stash_list(git, path)) == 2


def test_stale_selector_for_missing_entry_is_rejected(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-stale-missing", commits=1)
    configure_identity(git, path)
    repository, service = load(path)
    (path / "file0.txt").write_text("work\n", encoding="utf-8")
    saved = create(service, repository, "work")

    service.drop_stash(repository, saved)
    assert stash_list(git, path) == []
    (path / "file0.txt").write_text("0\n", encoding="utf-8")

    with pytest.raises(StashNotFoundError):
        service.apply_stash(repository, saved)
    with pytest.raises(StashNotFoundError):
        service.pop_stash(repository, saved)
    with pytest.raises(StashNotFoundError):
        service.drop_stash(repository, saved)
    assert service.get_status(repository) == ()


def test_drop_removes_only_selected_entry_and_keeps_index_and_worktree(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("stash-drop", commits=1)
    configure_identity(git, path)
    repository, service = load(path)

    (path / "first.txt").write_text("first\n", encoding="utf-8")
    first = create(service, repository, "first")
    (path / "second.txt").write_text("second\n", encoding="utf-8")
    second = create(service, repository, "second")
    assert [entry.commit_hash for entry in service.get_stashes(repository)] == [
        second.commit_hash,
        first.commit_hash,
    ]
    status_before = git(path, "status", "--porcelain")
    assert status_before == ""

    service.drop_stash(repository, first)

    remaining = service.get_stashes(repository)
    assert [entry.commit_hash for entry in remaining] == [second.commit_hash]
    assert git(path, "status", "--porcelain") == status_before == ""
    assert (path / "file0.txt").read_text(encoding="utf-8") == "0\n"
    assert not (path / "first.txt").exists()
    assert not (path / "second.txt").exists()
