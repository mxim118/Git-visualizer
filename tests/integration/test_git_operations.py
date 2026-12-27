"""Integration-тесты незавершённых Git-операций на временных репозиториях.

Проверяются реальные markers, ``porcelain=v2 -z``, восстановление старого пути
rename/delete, отметка разрешённых путей и Continue/Skip/Abort. Тесты не
меняют рабочий репозиторий проекта.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    ConflictPathNotUnmergedError,
    OperationNotAvailableError,
    OperationWriteBlockedError,
)
from git_visualizer.application.services.operation_service import (
    GitOperationService,
)
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.enums import ConflictType
from git_visualizer.domain.models import GitOperationKind
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner

MakeRepo = Callable[..., Path]
Git = Callable[..., str]

GIT_223_ENV = "GIT_223_EXECUTABLE"


def make_factory(*, git_executable: str = "git"):
    runner = GitRunner(git_executable=git_executable, default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def open_repository(path: Path, *, git_executable: str = "git"):
    factory = make_factory(git_executable=git_executable)
    repository = RepositoryService(factory).open_repository(path)
    return repository, GitOperationService(factory)


def commit_all(git: Git, path: Path, message: str) -> str:
    git(path, "add", "-A")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", message,
    )
    return git(path, "rev-parse", "HEAD").strip()


def configure(git: Git, path: Path) -> None:
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")


def start_conflicted_merge(git: Git, path: Path) -> None:
    """Создаёт конфликт modify/modify в ``a.txt`` через настоящий merge."""
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "checkout", "-q", "-b", "side")
    (path / "a.txt").write_text("side\n", encoding="utf-8")
    commit_all(git, path, "side")
    git(path, "checkout", "-q", "main")
    (path / "a.txt").write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main")
    result = subprocess.run(
        ["git", "merge", "--no-edit", "side"],
        cwd=path,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0


def rename_delete_repository(
    git: Git, make_repo: MakeRepo, name: str, *, rename_in_head: bool
) -> Path:
    path = make_repo(name, commits=1)
    configure(git, path)
    (path / "old.txt").write_text("base\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    git(path, "checkout", "-q", "-b", "side")
    if rename_in_head:
        git(path, "rm", "-q", "old.txt")
        commit_all(git, path, "delete side")
    else:
        git(path, "mv", "old.txt", "new.txt")
        commit_all(git, path, "rename side")
    git(path, "checkout", "-q", "main")
    if rename_in_head:
        git(path, "mv", "old.txt", "new.txt")
        commit_all(git, path, "rename main")
    else:
        git(path, "rm", "-q", "old.txt")
        commit_all(git, path, "delete main")
    subprocess.run(
        ["git", "merge", "--no-edit", "side"],
        cwd=path,
        capture_output=True,
        text=True,
    )
    return path


# --- обнаружение и возможности ---


def test_merge_conflict_state_then_mark_resolved_and_continue(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-merge", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    repository, service = open_repository(path)

    snapshot = service.get_snapshot(repository)
    state = snapshot.state
    assert state is not None
    assert state.kind is GitOperationKind.MERGE
    assert state.conflicted_paths == ("a.txt",)
    assert state.can_continue is False
    assert state.can_abort is True
    assert state.can_skip is False
    assert [c.conflict_type for c in snapshot.changes] == [
        ConflictType.BOTH_MODIFIED
    ]
    with pytest.raises(OperationWriteBlockedError):
        service.ensure_writes_allowed(repository)

    result = service.mark_resolved(repository, "a.txt")
    assert result.resolved is True
    assert result.snapshot.state is not None
    assert result.snapshot.state.can_continue is True

    completed = service.continue_operation(repository)
    assert completed.state is None
    assert git(path, "rev-list", "--parents", "-n", "1", "HEAD").count(" ") == 2
    assert not (path / ".git" / "MERGE_HEAD").exists()


def test_merge_abort_restores_head_and_worktree(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-abort", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    before = git(path, "rev-parse", "HEAD").strip()
    repository, service = open_repository(path)
    assert service.get_snapshot(repository).state is not None

    completed = service.abort_operation(repository)

    assert completed.state is None
    assert git(path, "rev-parse", "HEAD").strip() == before
    assert (path / "a.txt").read_text(encoding="utf-8") == "main\n"
    assert not (path / ".git" / "MERGE_HEAD").exists()


def test_unrelated_change_is_not_staged_by_mark_resolved(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-isolated", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    (path / "ordinary.txt").write_text("user change\n", encoding="utf-8")
    repository, service = open_repository(path)

    service.mark_resolved(repository, "a.txt")

    # Пользовательский файл остаётся неотслеживаемым: Stage All не выполнялся.
    status = git(path, "status", "--porcelain=v2", "-z")
    assert "? ordinary.txt" in status
    assert "ordinary.txt" not in git(path, "diff", "--cached", "--name-only")


def uses_ort_by_default() -> bool:
    version = GitRunner().get_version()
    return (version.major, version.minor) >= (2, 34)


def test_rename_delete_old_path_is_restored_in_both_orientations(
    make_repo: MakeRepo, git: Git
) -> None:
    # recursive reports the renamed destination as added, ort as deleted by the opposite side.
    conflict_types = (
        (ConflictType.DELETED_BY_US, ConflictType.DELETED_BY_THEM)
        if uses_ort_by_default()
        else (ConflictType.ADDED_BY_THEM, ConflictType.ADDED_BY_US)
    )
    for rename_in_head, conflict in zip((False, True), conflict_types, strict=True):
        path = rename_delete_repository(
            git,
            make_repo,
            f"op-ren-delete-{rename_in_head}",
            rename_in_head=rename_in_head,
        )
        repository, service = open_repository(path)
        snapshot = service.get_snapshot(repository)
        conflicted = [c for c in snapshot.changes if c.is_conflicted]

        assert len(conflicted) == 1
        assert conflicted[0].path == "new.txt"
        assert conflicted[0].old_path == "old.txt"
        assert conflicted[0].conflict_type is conflict

        result = service.mark_resolved(repository, "new.txt")
        assert result.resolved is True
        assert result.snapshot.state is not None
        assert result.snapshot.state.conflicted_paths == ()


def test_rename_rename_keeps_three_entries_and_stages_each_separately(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-ren-ren", commits=1)
    configure(git, path)
    (path / "old.txt").write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "checkout", "-q", "-b", "side")
    git(path, "mv", "old.txt", "new_side.txt")
    commit_all(git, path, "rename side")
    git(path, "checkout", "-q", "main")
    git(path, "mv", "old.txt", "new_main.txt")
    commit_all(git, path, "rename main")
    subprocess.run(
        ["git", "merge", "--no-edit", "side"],
        cwd=path,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(path)
    snapshot = service.get_snapshot(repository)
    assert snapshot.state is not None
    assert set(snapshot.state.conflicted_paths) == {
        "new_main.txt",
        "new_side.txt",
        "old.txt",
    }
    assert all(
        change.old_path is None
        for change in snapshot.changes
        if change.is_conflicted
    )

    service.mark_resolved(repository, "old.txt")
    paths = {
        change.path
        for change in service.get_snapshot(repository).changes
        if change.is_conflicted
    }
    assert paths == {"new_main.txt", "new_side.txt"}

    service.mark_resolved(repository, "new_main.txt")
    service.mark_resolved(repository, "new_side.txt")
    completed = service.continue_operation(repository)
    assert completed.state is None


def test_two_conflicts_are_marked_independently(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-two-conflicts", commits=1)
    configure(git, path)
    for name in ("a.txt", "b.txt"):
        (path / name).write_text("base\n", encoding="utf-8")
        commit_all(git, path, f"base {name}")
    git(path, "checkout", "-q", "-b", "side")
    for name in ("a.txt", "b.txt"):
        (path / name).write_text("side\n", encoding="utf-8")
    commit_all(git, path, "side")
    git(path, "checkout", "-q", "main")
    for name in ("a.txt", "b.txt"):
        (path / name).write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main")
    subprocess.run(
        ["git", "merge", "--no-edit", "side"],
        cwd=path,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(path)
    assert set(service.get_snapshot(repository).state.conflicted_paths) == {
        "a.txt",
        "b.txt",
    }

    service.mark_resolved(repository, "a.txt")

    remaining = service.get_snapshot(repository).state.conflicted_paths
    assert remaining == ("b.txt",)


def test_unusual_paths_are_marked_resolved_literally(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-unusual-paths", commits=1)
    configure(git, path)
    names = ("-dash.txt", "пробел файл.txt", "[ab].txt")
    for name in names:
        (path / name).write_text("base\n", encoding="utf-8")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    (path / "b.txt").write_text("b\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "checkout", "-q", "-b", "side")
    for name in names:
        (path / name).write_text("side\n", encoding="utf-8")
    commit_all(git, path, "side")
    git(path, "checkout", "-q", "main")
    for name in names:
        (path / name).write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main")
    subprocess.run(
        ["git", "merge", "--no-edit", "side"],
        cwd=path,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(path)
    snapshot = service.get_snapshot(repository)
    assert snapshot.state is not None
    assert set(snapshot.state.conflicted_paths) == set(names)

    for name in names:
        result = service.mark_resolved(repository, name)
        assert result.resolved is True

    status = git(path, "status", "--porcelain=v2")
    assert "u " not in status
    # Literal pathspec: a.txt/b.txt не были добавлены вместо [ab].txt.
    assert "a.txt" not in git(path, "diff", "--cached", "--name-only")
    assert "b.txt" not in git(path, "diff", "--cached", "--name-only")
    assert service.continue_operation(repository).state is None


def test_mark_resolved_rejects_ordinary_and_unknown_paths(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-mark-invalid", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    repository, service = open_repository(path)

    with pytest.raises(ConflictPathNotUnmergedError):
        service.mark_resolved(repository, "not-a-conflict.txt")

    with pytest.raises(OperationNotAvailableError):
        service.continue_operation(repository)  # остался конфликт


def test_cherry_pick_conflict_skip_and_abort(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-cherry", commits=1)
    configure(git, path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "checkout", "-q", "-b", "side")
    (path / "a.txt").write_text("side\n", encoding="utf-8")
    target = commit_all(git, path, "side")
    git(path, "checkout", "-q", "main")
    (path / "a.txt").write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main")
    subprocess.run(
        ["git", "cherry-pick", target],
        cwd=path,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(path)
    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.CHERRY_PICK
    assert state.can_skip is True and state.can_abort is True

    completed = service.skip_operation(repository)
    assert completed.state is None
    assert not (path / ".git" / "CHERRY_PICK_HEAD").exists()


def test_empty_cherry_pick_offers_skip_not_continue(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-empty-cherry", commits=1)
    configure(git, path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "checkout", "-q", "-b", "side")
    (path / "a.txt").write_text("base\nextra\n", encoding="utf-8")
    target = commit_all(git, path, "side adds extra")
    git(path, "checkout", "-q", "main")
    (path / "a.txt").write_text("base\nextra\n", encoding="utf-8")
    commit_all(git, path, "main adds extra independently")
    result = subprocess.run(
        ["git", "cherry-pick", target],
        cwd=path,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    repository, service = open_repository(path)
    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.CHERRY_PICK
    assert state.conflicted_paths == ()
    assert state.can_continue is False
    assert state.can_skip is True
    assert state.can_abort is True

    before = git(path, "rev-parse", "HEAD").strip()
    completed = service.skip_operation(repository)
    assert completed.state is None
    assert git(path, "rev-parse", "HEAD").strip() == before


def test_empty_revert_is_not_an_active_operation(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-empty-revert", commits=1)
    configure(git, path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    target = commit_all(git, path, "base")
    subprocess.run(
        ["git", "revert", "--no-edit", target],
        cwd=path,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "revert", "--no-edit", target],
        cwd=path,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(path)

    assert service.get_snapshot(repository).state is None
    with pytest.raises(OperationNotAvailableError):
        service.skip_operation(repository)


def test_cherry_pick_rename_rename_keeps_three_entries(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-cp-rr", commits=1)
    configure(git, path)
    (path / "old.txt").write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "checkout", "-q", "-b", "side")
    git(path, "mv", "old.txt", "new_side.txt")
    target = commit_all(git, path, "side rename")
    git(path, "checkout", "-q", "main")
    git(path, "mv", "old.txt", "new_main.txt")
    commit_all(git, path, "main rename")
    subprocess.run(
        ["git", "cherry-pick", target],
        cwd=path,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(path)
    snapshot = service.get_snapshot(repository)
    assert snapshot.state is not None
    assert snapshot.state.kind is GitOperationKind.CHERRY_PICK
    assert set(snapshot.state.conflicted_paths) == {
        "new_main.txt",
        "new_side.txt",
        "old.txt",
    }
    assert service.skip_operation(repository).state is None


def test_revert_rename_delete_conflict_and_abort(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-revert-rd", commits=1)
    configure(git, path)
    (path / "old.txt").write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "mv", "old.txt", "new.txt")
    rename = commit_all(git, path, "rename")
    git(path, "rm", "-q", "new.txt")
    commit_all(git, path, "delete new")
    result = subprocess.run(
        ["git", "revert", "--no-edit", rename],
        cwd=path,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    repository, service = open_repository(path)
    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.REVERT
    assert state.conflicted_paths == ("old.txt",)
    conflicted = [
        change
        for change in service.get_snapshot(repository).changes
        if change.is_conflicted
    ]
    assert conflicted[0].path == "old.txt"
    assert conflicted[0].old_path == "new.txt"
    conflict_type = (
        ConflictType.DELETED_BY_US if uses_ort_by_default() else ConflictType.ADDED_BY_THEM
    )
    assert conflicted[0].conflict_type is conflict_type
    assert service.abort_operation(repository).state is None


def test_revert_conflict_mark_resolved_and_continue(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-revert", commits=1)
    configure(git, path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    target = commit_all(git, path, "base")
    (path / "a.txt").write_text("changed\n", encoding="utf-8")
    commit_all(git, path, "changed")
    result = subprocess.run(
        ["git", "revert", "--no-edit", target],
        cwd=path,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    repository, service = open_repository(path)
    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.REVERT

    # Разрешаем конфликт «как в базовой версии» и продолжаем.
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    service.mark_resolved(repository, "a.txt")
    completed = service.continue_operation(repository)
    assert completed.state is None
    assert git(path, "log", "-1", "--format=%s").strip() == 'Revert "base"'


def test_continue_survives_inherited_bad_git_editor(
    make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_repo("op-editor", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    repository, service = open_repository(path)
    service.mark_resolved(repository, "a.txt")
    monkeypatch.setenv("GIT_EDITOR", "definitely-not-an-editor")

    completed = service.continue_operation(repository)

    assert completed.state is None


# --- неподдерживаемые и неоднозначные состояния ---


def test_ordinary_stopped_rebase_blocks_other_writes(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-rebase", commits=1)
    configure(git, path)
    git(path, "checkout", "-q", "-b", "side")
    (path / "file0.txt").write_text("side\n", encoding="utf-8")
    commit_all(git, path, "side")
    git(path, "checkout", "-q", "main")
    (path / "file0.txt").write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main")
    subprocess.run(
        ["git", "rebase", "side"],
        cwd=path,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(path)
    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.REBASE
    assert state.can_continue is False
    assert state.can_skip and state.can_abort
    with pytest.raises(OperationWriteBlockedError):
        service.ensure_writes_allowed(repository)
    subprocess.run(
        ["git", "rebase", "--abort"], cwd=path, capture_output=True, text=True
    )


def test_bisect_is_unsupported(make_repo: MakeRepo, git: Git) -> None:
    """An incomplete external start remains read-only, now explicitly UNKNOWN."""
    path = make_repo("op-bisect", commits=2)
    configure(git, path)
    git(path, "bisect", "start")
    head = git(path, "rev-parse", "HEAD")
    refs = git(path, "show-ref")
    index = git(path, "ls-files", "--stage")
    markers = {name: (path / ".git" / name).read_bytes()
               for name in ("BISECT_START", "BISECT_LOG")}
    repository, service = open_repository(path)
    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.UNKNOWN
    assert state.reason == "ambiguous-markers" and not state.is_supported
    assert state.bisect is None
    assert not (state.can_continue or state.can_skip or state.can_abort)

    with pytest.raises(OperationWriteBlockedError):
        service.ensure_writes_allowed(repository)
    for action in (service.continue_operation, service.skip_operation, service.abort_operation):
        with pytest.raises(OperationNotAvailableError):
            action(repository)
    assert git(path, "rev-parse", "HEAD") == head
    assert git(path, "show-ref") == refs
    assert git(path, "ls-files", "--stage") == index
    assert all((path / ".git" / name).read_bytes() == value
               for name, value in markers.items())
    git(path, "bisect", "reset")


def test_sequencer_is_always_unsupported(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-sequencer", commits=1)
    configure(git, path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "checkout", "-q", "-b", "side")
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    first = commit_all(git, path, "one")
    (path / "a.txt").write_text("two\n", encoding="utf-8")
    second = commit_all(git, path, "two")
    git(path, "checkout", "-q", "main")
    (path / "a.txt").write_text("main\n", encoding="utf-8")
    commit_all(git, path, "main")
    subprocess.run(
        ["git", "cherry-pick", first, second],
        cwd=path,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(path)
    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.UNSUPPORTED
    assert state.can_continue is False
    assert state.can_skip is False
    assert state.can_abort is False


def test_linked_worktree_markers_are_found(make_repo: MakeRepo, git: Git) -> None:
    root = make_repo("op-worktree", commits=1)
    configure(git, root)
    (root / "file0.txt").write_text("main\n", encoding="utf-8")
    commit_all(git, root, "main change")
    worktree = root.parent / "op-worktree-linked"
    git(root, "worktree", "add", "-q", "-b", "linked", str(worktree), "HEAD~1")
    (worktree / "file0.txt").write_text("linked\n", encoding="utf-8")
    commit_all(git, worktree, "linked change")
    subprocess.run(
        ["git", "merge", "--no-edit", "main"],
        cwd=worktree,
        capture_output=True,
        text=True,
    )
    repository, service = open_repository(worktree)
    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.MERGE
    assert state.conflicted_paths == ("file0.txt",)


def test_operation_started_by_external_git_survives_reopen(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("op-reopen", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    first_repository, first_service = open_repository(path)
    assert first_service.get_snapshot(first_repository).state is not None

    second_repository, second_service = open_repository(path)
    state = second_service.get_snapshot(second_repository).state
    assert state is not None
    assert state.kind is GitOperationKind.MERGE


# --- совместимость Git 2.23 ---


def _git_223_executable() -> str:
    executable = os.environ.get(GIT_223_ENV)
    if not executable:
        pytest.skip(f"{GIT_223_ENV} is not set: portable Git 2.23 is unavailable")
    if not Path(executable).is_file():
        pytest.skip(f"{GIT_223_ENV} points to a missing executable: {executable}")
    return executable


def test_git_223_operation_workflow(make_repo: MakeRepo, git: Git) -> None:
    executable = _git_223_executable()
    path = make_repo("op-git223", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    repository, service = open_repository(path, git_executable=executable)

    state = service.get_snapshot(repository).state
    assert state is not None
    assert state.kind is GitOperationKind.MERGE
    assert state.conflicted_paths == ("a.txt",)

    result = service.mark_resolved(repository, "a.txt")
    assert result.resolved is True
    completed = service.continue_operation(repository)
    assert completed.state is None
    assert git(path, "log", "-1", "--format=%s").strip().startswith("Merge")
