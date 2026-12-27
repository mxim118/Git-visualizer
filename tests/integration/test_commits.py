"""Integration-тесты создания коммита на реальном Git и в GUI."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from stat import S_IREAD, S_IWRITE
from threading import Event

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMessageBox

from git_visualizer.application.errors import (
    AmendUnavailableError,
    CherryPickUnavailableError,
    OperationWriteBlockedError,
    RevertUnavailableError,
)
from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.changes_service import ChangesService
from git_visualizer.application.services.commit_service import CommitService
from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.application.services.git_environment_service import (
    GitEnvironmentService,
)
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.identity_service import IdentityService
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.application.services.remote_service import RemoteService
from git_visualizer.domain.models import Commit, GitOperationKind, Repository
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind, GitTimeoutError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.windows.main_window import MainWindow

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


def make_factory():
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def load(path: Path) -> tuple[Repository, CommitService]:
    factory = make_factory()
    return RepositoryService(factory).open_repository(path), CommitService(factory)


def configure_author(git: Git, path: Path) -> None:
    """Локальная идентичность автора: глобальный конфиг в тестах отключён."""
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")


def build_controller() -> RepositoryController:
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return RepositoryController(
        repository_service=RepositoryService(factory),
        history_service=HistoryService(factory),
        branch_service=BranchService(factory),
        tag_service=TagService(factory),
        graph_service=GraphService(),
        diff_service=DiffService(factory),
        changes_service=ChangesService(factory),
        commit_service=CommitService(factory),
        operation_service=GitOperationService(factory),
        remote_service=RemoteService(factory),
        identity_service=IdentityService(factory),
        git_environment_service=GitEnvironmentService(runner),
    )


def wait_until(
    qt_app,
    predicate: Callable[[], bool],
    *,
    timeout: float = 15.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("условие не выполнилось за отведённое время")
        qt_app.processEvents()
        time.sleep(0.01)
    qt_app.processEvents()


# --- CommitService на реальном Git ---


def test_commit_creates_commit_from_staged_files(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("commit-success", commits=1)
    configure_author(git, path)
    staged = path / "новый файл с пробелами.txt"
    staged.write_text("staged content\n", encoding="utf-8")
    git(path, "add", "--", staged.name)
    repository, service = load(path)
    message = "Заголовок коммита\n\nТело с юникодом: привет\n"

    service.commit(repository, message)

    head = git(path, "rev-parse", "HEAD").strip()
    assert git(path, "log", "-1", "--format=%s").strip() == "Заголовок коммита"
    assert git(path, "log", "-1", "--format=%b").strip() == "Тело с юникодом: привет"
    changed = git(
        path, "-c", "core.quotePath=false", "show", "--name-only", "--format=", "HEAD"
    )
    assert "новый файл с пробелами.txt" in changed.splitlines()
    assert git(path, "status", "--porcelain") == ""
    assert staged.read_text(encoding="utf-8") == "staged content\n"

    # Снимок Repository описывает HEAD на момент открытия; после коммита нужен новый.
    reopened = RepositoryService(make_factory()).open_repository(path)
    assert reopened.head_commit == head


def test_commit_creates_initial_commit_in_repository_without_commits(
    make_repo: MakeRepo, git: Git
) -> None:
    """Первый коммит в пустом репозитории: HEAD появляется, файлы не теряются."""
    path = make_repo("commit-initial", commits=0)
    configure_author(git, path)
    staged = path / "первый файл.txt"
    staged.write_text("initial content\n", encoding="utf-8")
    git(path, "add", "--", staged.name)
    untracked = path / "untracked.txt"
    untracked.write_text("untracked content\n", encoding="utf-8")
    repository, service = load(path)

    assert repository.is_unborn
    assert repository.head_commit is None
    assert repository.current_branch == "main"

    service.commit(
        repository,
        "Initial commit\n\nПервый коммит в пустом репозитории",
    )

    head = git(path, "rev-parse", "HEAD").strip()
    reopened = RepositoryService(make_factory()).open_repository(path)
    assert not reopened.is_unborn
    assert not reopened.is_detached
    assert reopened.head_commit == head
    assert reopened.current_branch == "main"
    # У первого коммита нет родителей.
    assert git(path, "log", "-1", "--format=%P").strip() == ""
    assert git(path, "log", "-1", "--format=%s").strip() == "Initial commit"
    assert (
        git(path, "log", "-1", "--format=%b").strip()
        == "Первый коммит в пустом репозитории"
    )
    changed = [
        line
        for line in git(
            path,
            "-c",
            "core.quotePath=false",
            "show",
            "--name-only",
            "--format=",
            "HEAD",
        ).splitlines()
        if line
    ]
    assert changed == [staged.name]
    # Ни рабочая копия, ни untracked-файл не пострадали; в коммит попал только индекс.
    assert staged.read_text(encoding="utf-8") == "initial content\n"
    assert untracked.read_text(encoding="utf-8") == "untracked content\n"
    assert git(path, "status", "--porcelain") == "?? untracked.txt\n"


def test_commit_is_rejected_when_index_is_empty(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("commit-empty-index", commits=1)
    file = path / "file0.txt"
    file.write_text("unstaged change\n", encoding="utf-8")
    (path / "untracked.txt").write_text("untracked\n", encoding="utf-8")
    repository, service = load(path)
    head_before = git(path, "rev-parse", "HEAD").strip()

    with pytest.raises(ValueError):
        service.commit(repository, "Message")

    assert git(path, "rev-parse", "HEAD").strip() == head_before
    assert file.read_text(encoding="utf-8") == "unstaged change\n"
    status = git(path, "status", "--porcelain")
    assert " M file0.txt" in status
    assert "?? untracked.txt" in status


def test_unstaged_changes_do_not_get_into_commit(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("commit-staged-only", commits=1)
    configure_author(git, path)
    both = path / "file0.txt"
    both.write_text("staged version\n", encoding="utf-8")
    git(path, "add", "--", "file0.txt")
    # После git add файл изменён ещё раз: в индексе staged, в рабочей директории — нет.
    both.write_text("worktree version\n", encoding="utf-8")
    unstaged = path / "file1.txt"
    unstaged.write_text("only in worktree\n", encoding="utf-8")
    repository, service = load(path)

    service.commit(repository, "Commit staged snapshot")

    committed = git(path, "show", "HEAD:file0.txt")
    assert committed.replace("\r\n", "\n") == "staged version\n"
    # Рабочая директория не изменена коммитом, а unstaged-файл в коммит не попал.
    assert both.read_text(encoding="utf-8") == "worktree version\n"
    assert unstaged.read_text(encoding="utf-8") == "only in worktree\n"
    changed = git(path, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert "file0.txt" in changed
    assert "file1.txt" not in changed
    status = git(path, "status", "--porcelain")
    assert " M file0.txt" in status
    assert "?? file1.txt" in status


def test_commit_without_author_configuration_is_reported(
    make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_repo("commit-no-author", commits=1)
    for variable in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "EMAIL",
    ):
        monkeypatch.delenv(variable, raising=False)
    (path / "staged.txt").write_text("staged\n", encoding="utf-8")
    git(path, "add", "--", "staged.txt")
    repository, service = load(path)
    head_before = git(path, "rev-parse", "HEAD").strip()

    with pytest.raises(GitCommandError) as info:
        service.commit(repository, "Message")

    assert info.value.kind is GitErrorKind.MISSING_AUTHOR
    assert git(path, "rev-parse", "HEAD").strip() == head_before
    assert "fatal:" in info.value.stderr


def test_commit_hook_failure_is_reported_without_crashing(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("commit-hook", commits=1)
    configure_author(git, path)
    hooks = path / "custom-hooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text(
        "#!/bin/sh\n"
        "echo 'pre-commit rejected by test' >&2\n"
        "exit 1\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    git(path, "config", "core.hooksPath", str(hooks))
    (path / "staged.txt").write_text("staged\n", encoding="utf-8")
    git(path, "add", "--", "staged.txt")
    repository, service = load(path)
    head_before = git(path, "rev-parse", "HEAD").strip()

    # Отказ хука — типизированная ошибка Git, а не падение приложения.
    with pytest.raises(GitCommandError) as info:
        service.commit(repository, "Message")

    assert info.value.returncode != 0
    assert info.value.command[-3:] == ("commit", "-F", "-")
    assert git(path, "rev-parse", "HEAD").strip() == head_before
    # В песочнице Windows запуск sh для хука может сам завершиться ошибкой —
    # приложение всё равно получает GitCommandError с диагностикой.
    assert info.value.stderr or info.value.stdout


def test_commit_with_unmerged_files_returns_typed_error(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("commit-unmerged", commits=0)
    configure_author(git, path)
    file = path / "conflict.txt"
    file.write_text("base\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    git(path, "switch", "-q", "-c", "feature")
    file.write_text("feature\n", encoding="utf-8")
    git(path, "commit", "-q", "-am", "feature")
    git(path, "switch", "-q", "main")
    file.write_text("main\n", encoding="utf-8")
    git(path, "commit", "-q", "-am", "main")
    with pytest.raises(GitCommandError):
        git(path, "merge", "feature")
    # В индексе есть staged-файл, поэтому CommitService доходит до Git и получает
    # его собственное сообщение о неразрешённом конфликте.
    (path / "staged.txt").write_text("staged\n", encoding="utf-8")
    git(path, "add", "--", "staged.txt")
    repository, service = load(path)

    with pytest.raises(GitCommandError) as info:
        service.commit(repository, "Message")

    assert info.value.kind is GitErrorKind.UNMERGED_FILES
    assert "unmerged files" in info.value.stderr


# --- GUI-поток: коммит через нижнюю панель Changes ---


def open_window(
    qt_app,
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings,
) -> MainWindow:
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    window = MainWindow(build_controller(), settings)
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window


def test_gui_commit_updates_history_graph_refs_and_changes(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    path = make_repo("gui-commit", commits=1)
    configure_author(git, path)
    staged = path / "staged.txt"
    staged.write_text("staged content\n", encoding="utf-8")
    git(path, "add", "--", "staged.txt")
    unstaged = path / "file0.txt"
    unstaged.write_text("worktree change\n", encoding="utf-8")
    window = open_window(qt_app, path, monkeypatch, app_settings)
    shown: list[tuple[str, BaseException]] = []
    try:
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, exc, **kwargs: shown.append((title, exc)),
        )
        panel = window.workspace_page.changes_panel
        wait_until(
            qt_app,
            lambda: len(panel.staged_files) == 1
            and [change.path for change in panel.unstaged_files] == ["file0.txt"],
        )
        panel.commit_button.click()
        wait_until(qt_app, lambda: not window.commit_overlay.isHidden())
        assert "Введите сообщение" in window.commit_overlay.hint_label.text()
        window.commit_overlay.message_edit.setPlainText("Коммит из GUI")
        assert "Staged (1)" in window.commit_overlay.hint_label.text()
        assert window.commit_overlay.commit_button.isEnabled()

        window.commit_overlay.commit_button.click()

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.workspace_data.commits[0].subject
            == "Коммит из GUI",
        )
        wait_until(
            qt_app,
            lambda: window.commit_overlay.isHidden()
            and window.commit_overlay.message == ""
            and not panel.staged_files
            and [change.path for change in panel.unstaged_files] == ["file0.txt"],
        )
        assert shown == []
        assert not panel.is_busy
        assert "Нет staged-изменений" in panel.commit_button.toolTip()

        data = window.workspace_page.workspace_data
        head = git(path, "rev-parse", "HEAD").strip()
        assert data is not None
        assert data.repository.head_commit == head
        assert data.repository.current_branch == "main"
        assert window.workspace_page.graph_view.commit_count == 2
        assert any(
            label.name == "main" for label in data.ref_labels[data.commits[0].hash]
        )
        # В коммит попал только staged-файл; рабочая директория сохранена.
        changed = git(path, "show", "--name-only", "--format=", "HEAD").splitlines()
        assert "staged.txt" in changed
        assert "file0.txt" not in changed
        assert unstaged.read_text(encoding="utf-8") == "worktree change\n"
        status = git(path, "status", "--porcelain")
        assert " M file0.txt" in status
        assert "staged.txt" not in status
    finally:
        window.close()


def test_gui_initial_commit_in_repository_without_commits(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    """GUI: Stage и Commit в пустом репозитории создают первый root-коммит."""
    path = make_repo("gui-initial-commit", commits=0)
    configure_author(git, path)
    staged = path / "первый файл.txt"
    staged.write_text("initial content\n", encoding="utf-8")
    untracked = path / "untracked.txt"
    untracked.write_text("untracked content\n", encoding="utf-8")
    window = open_window(qt_app, path, monkeypatch, app_settings)
    shown: list[tuple[str, BaseException]] = []
    try:
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, exc, **kwargs: shown.append((title, exc)),
        )
        panel = window.workspace_page.changes_panel
        wait_until(
            qt_app,
            lambda: {change.path for change in panel.unstaged_files}
            == {staged.name, untracked.name},
        )
        assert panel.staged_files == ()
        assert not panel.commit_button.isEnabled()

        assert panel.select_file(staged.name, staged=False)
        panel.stage_button.click()

        wait_until(
            qt_app,
            lambda: [change.path for change in panel.staged_files] == [staged.name]
            and [change.path for change in panel.unstaged_files] == [untracked.name],
        )
        assert panel.commit_button.isEnabled()

        panel.commit_button.click()
        wait_until(qt_app, lambda: not window.commit_overlay.isHidden())
        window.commit_overlay.message_edit.setPlainText(
            "Initial commit\n\nПервый коммит в пустом репозитории"
        )
        assert window.commit_overlay.commit_button.isEnabled()
        window.commit_overlay.commit_button.click()

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and bool(window.workspace_page.workspace_data.commits)
            and window.workspace_page.workspace_data.commits[0].subject
            == "Initial commit",
        )
        wait_until(
            qt_app,
            lambda: window.commit_overlay.isHidden()
            and panel.staged_files == ()
            and [change.path for change in panel.unstaged_files] == [untracked.name],
        )
        assert shown == []
        assert not panel.is_busy

        data = window.workspace_page.workspace_data
        head = git(path, "rev-parse", "HEAD").strip()
        assert data is not None
        assert not data.repository.is_unborn
        assert not data.repository.is_detached
        assert data.repository.head_commit == head
        assert data.repository.current_branch == "main"
        assert data.commits[0].is_root
        assert data.commits[0].parent_hashes == ()
        assert window.workspace_page.graph_view.commit_count == 1
        assert any(
            label.name == "main" for label in data.ref_labels[data.commits[0].hash]
        )
        assert staged.read_text(encoding="utf-8") == "initial content\n"
        assert untracked.read_text(encoding="utf-8") == "untracked content\n"
        assert git(path, "status", "--porcelain") == "?? untracked.txt\n"
        changed = [
            line
            for line in git(
                path,
                "-c",
                "core.quotePath=false",
                "show",
                "--name-only",
                "--format=",
                "HEAD",
            ).splitlines()
            if line
        ]
        assert changed == [staged.name]
    finally:
        window.close()


def test_gui_commit_error_without_author_keeps_application_alive(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    path = make_repo("gui-commit-error", commits=1)
    for variable in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "EMAIL",
    ):
        monkeypatch.delenv(variable, raising=False)
    (path / "staged.txt").write_text("staged\n", encoding="utf-8")
    git(path, "add", "--", "staged.txt")
    window = open_window(qt_app, path, monkeypatch, app_settings)
    shown: list[tuple[str, BaseException, dict[str, object]]] = []
    try:
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, exc, **kwargs: shown.append((title, exc, kwargs)),
        )
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: len(panel.staged_files) == 1)
        panel.commit_button.click()
        wait_until(qt_app, lambda: not window.commit_overlay.isHidden())
        window.commit_overlay.message_edit.setPlainText("Не пройдёт")

        window.commit_overlay.commit_button.click()

        wait_until(qt_app, lambda: bool(shown))
        wait_until(qt_app, lambda: len(panel.staged_files) == 1)
        wait_until(qt_app, lambda: not panel.is_busy)
        title, error, kwargs = shown[0]
        assert title == "Не удалось создать коммит"
        assert isinstance(error, GitCommandError)
        assert error.kind is GitErrorKind.MISSING_AUTHOR
        assert "user.name" in kwargs["message"]
        # Приложение осталось в рабочей области, коммит не создан, данные целы.
        assert window.stack.currentWidget() is window.workspace_page
        assert window.workspace_page.workspace_data is not None
        assert window.workspace_page.workspace_data.commits[0].subject == "commit 0"
        assert not window.commit_overlay.isHidden()
        assert window.commit_overlay.message == "Не пройдёт"
        assert len(panel.staged_files) == 1
        assert git(path, "log", "-1", "--format=%s").strip() == "commit 0"
    finally:
        window.close()


AMEND_MESSAGE = "Первая строка\nВторая строка заголовка\n\nТело\n\n\nКонец\n\n"


def raw_commit_message(git: Git, path: Path) -> str:
    return git(path, "cat-file", "commit", "HEAD").split("\n\n", 1)[1]


def test_amend_no_edit_keeps_message_and_author_and_commits_only_index(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("amend-no-edit", commits=2)
    configure_author(git, path)
    git(path, "-c", "commit.cleanup=verbatim", "commit", "--amend", "-F", "-", stdin=AMEND_MESSAGE)
    repository, service = load(path)
    old_head = repository.head_commit
    original_author = git(path, "log", "-1", "--format=%an <%ae> %aI")
    original_parents = git(path, "log", "-1", "--format=%P")
    git(path, "config", "user.name", "Amend Committer")
    git(path, "config", "user.email", "committer@example.com")
    git(path, "config", "commit.cleanup", "strip")
    git(path, "tag", "original")
    git(path, "update-ref", "refs/remotes/origin/main", "HEAD")
    (path / "file1.txt").write_text("staged version\n", encoding="utf-8")
    (path / "staged.txt").write_text("new staged file\n", encoding="utf-8")
    git(path, "add", "--", "file1.txt", "staged.txt")
    (path / "file1.txt").write_text("unstaged version\n", encoding="utf-8")
    (path / "file0.txt").write_text("other unstaged change\n", encoding="utf-8")
    (path / "untracked.txt").write_text("untracked\n", encoding="utf-8")

    preview = service.prepare_amend(repository, old_head)
    assert preview.message == AMEND_MESSAGE
    assert preview.staged_count == 2
    service.amend(repository, old_head, preview.message)

    assert git(path, "rev-parse", "HEAD").strip() != old_head
    assert git(path, "rev-parse", "original", "refs/remotes/origin/main").splitlines() == [
        old_head, old_head
    ]
    assert git(path, "log", "-1", "--format=%an <%ae> %aI") == original_author
    assert git(path, "log", "-1", "--format=%cn").strip() == "Amend Committer"
    assert git(path, "log", "-1", "--format=%P") == original_parents
    assert raw_commit_message(git, path) == AMEND_MESSAGE
    assert git(path, "show", "HEAD:file1.txt").splitlines() == ["staged version"]
    assert git(path, "show", "HEAD:file0.txt").splitlines() == ["0"]
    assert "staged.txt" in git(path, "ls-tree", "--name-only", "HEAD").splitlines()
    assert "untracked.txt" not in git(path, "ls-tree", "--name-only", "HEAD").splitlines()
    assert set(git(path, "status", "--porcelain").splitlines()) == {
        " M file0.txt", " M file1.txt", "?? untracked.txt"
    }


def test_amend_message_only_preserves_tree_dirty_worktree_and_multiline_text(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("amend-message-only")
    configure_author(git, path)
    git(path, "config", "commit.cleanup", "strip")
    original_tree = git(path, "rev-parse", "HEAD^{tree}")
    (path / "file0.txt").write_text("unstaged\n", encoding="utf-8")
    (path / "untracked.txt").write_text("untracked\n", encoding="utf-8")
    repository, service = load(path)
    head = repository.head_commit
    preview = service.prepare_amend(repository, head)

    assert preview.staged_count == 0
    with pytest.raises(AmendUnavailableError, match="no_changes"):
        service.amend(repository, head, preview.message)
    with pytest.raises(ValueError, match="Commit message"):
        service.amend(repository, head, " \n\t")
    assert git(path, "rev-parse", "HEAD").strip() == head

    service.amend(repository, head, AMEND_MESSAGE)

    assert git(path, "rev-parse", "HEAD").strip() != head
    assert git(path, "rev-parse", "HEAD^{tree}") == original_tree
    assert git(path, "status", "--porcelain").splitlines() == [" M file0.txt", "?? untracked.txt"]
    assert raw_commit_message(git, path) == AMEND_MESSAGE


def test_amend_executes_at_detached_head_in_linked_worktree(
    tmp_path: Path, make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("amend-shared")
    configure_author(git, path)
    linked = tmp_path / "linked worktree"
    git(path, "worktree", "add", "--detach", str(linked), "HEAD")
    repository, service = load(linked)
    head = repository.head_commit
    assert repository.is_detached
    assert service.prepare_amend(repository, head).staged_count == 0

    service.amend(repository, head, AMEND_MESSAGE)

    assert git(path, "rev-parse", "HEAD").strip() == head
    assert git(linked, "rev-parse", "HEAD").strip() != head
    assert raw_commit_message(git, linked) == AMEND_MESSAGE


@pytest.mark.parametrize("reason", ["hook", "identity", "empty_tree"])
def test_amend_propagates_git_failure_with_diagnostic(
    reason: str, make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_repo("amend-failure")
    configure_author(git, path)
    if reason == "hook":
        hooks = path / ".git" / "hooks"
        hook = hooks / "pre-commit"
        hook.write_bytes(b"#!/bin/sh\necho 'test hook rejected amend' >&2\nexit 1\n")
        hook.chmod(0o755)
    elif reason == "identity":
        for variable in ("GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
            monkeypatch.delenv(variable, raising=False)
        git(path, "config", "--unset", "user.name")
        git(path, "config", "--unset", "user.email")
        git(path, "config", "user.useConfigOnly", "true")
    else:
        git(path, "commit", "--allow-empty", "-m", "Original empty commit")
    repository, service = load(path)
    head = repository.head_commit

    with pytest.raises(GitCommandError) as raised:
        service.amend(repository, head, AMEND_MESSAGE)

    assert git(path, "rev-parse", "HEAD").strip() == head
    error = raised.value
    if reason == "hook":
        assert "test hook rejected amend" in error.stderr
    elif reason == "identity":
        assert error.kind is GitErrorKind.MISSING_AUTHOR
    else:
        assert "would make" in error.stderr and "empty" in error.stderr


def graph_amend_action(window: MainWindow, commit_hash: str):
    menu = window.workspace_page.graph_view.build_commit_menu(commit_hash)
    action = next(
        (action for action in menu.actions() if action.objectName() == "graph_amend_commit"),
        None,
    )
    return menu, action


@pytest.mark.parametrize("select_head", [True, False])
def test_gui_amend_head_only_default_cancel_and_selection(
    select_head: bool, qt_app, make_repo: MakeRepo, git: Git,
    monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    path = make_repo("gui-amend", commits=2)
    configure_author(git, path)
    original_message = "Subject\n\nOriginal body\n\n\nEnd\n"
    git(path, "-c", "commit.cleanup=verbatim", "commit", "--amend", "-F", "-", stdin=original_message)
    head, parent = git(path, "rev-parse", "HEAD", "HEAD^").splitlines()
    (path / "staged.txt").write_text("staged\n", encoding="utf-8")
    git(path, "add", "--", "staged.txt")
    (path / "file0.txt").write_text("unstaged\n", encoding="utf-8")
    index = (path / ".git" / "index").read_bytes()
    refs = git(path, "for-each-ref")
    status = git(path, "--no-optional-locks", "status", "--porcelain")
    window = open_window(qt_app, path, monkeypatch, app_settings)
    window.show()
    try:
        shown = []
        monkeypatch.setattr(window, "_show_error", lambda *args, **kwargs: shown.append(args))
        panel = window.workspace_page.changes_panel
        graph = window.workspace_page.graph_view
        wait_until(qt_app, lambda: len(panel.staged_files) == 1)
        assert graph_amend_action(window, parent)[1] is None
        assert graph_amend_action(window, head[:12])[1] is None
        menu, action = graph_amend_action(window, head)
        assert action is not None and action.isEnabled()
        assert action.text() == "Изменить последний коммит (Amend)"
        graph.select_commit(head if select_head else parent, emit_signal=True)
        action.trigger()
        overlay = window.commit_overlay
        wait_until(qt_app, lambda: not overlay.isHidden())
        assert overlay.message == original_message
        assert "Файлов в Staged: 1." in overlay.hint_label.text()
        assert overlay.cancel_button.text() == "Отмена"
        assert overlay.cancel_button.isDefault()
        assert overlay.cancel_button.hasFocus()
        assert "hash" in overlay.warning_label.text().lower()
        assert "Push" in overlay.warning_label.text()
        assert overlay.commit_button.isEnabled()

        QTest.keyClick(overlay.cancel_button, Qt.Key.Key_Return)
        assert overlay.isHidden()
        assert git(path, "rev-parse", "HEAD").strip() == head
        assert git(path, "for-each-ref") == refs
        assert git(path, "--no-optional-locks", "status", "--porcelain") == status
        assert (path / ".git" / "index").read_bytes() == index
        assert (path / "staged.txt").read_text(encoding="utf-8") == "staged\n"
        assert (path / "file0.txt").read_text(encoding="utf-8") == "unstaged\n"

        action.trigger()
        wait_until(qt_app, lambda: not overlay.isHidden())
        overlay.message_edit.setPlainText(AMEND_MESSAGE)
        overlay.commit_button.setFocus()
        # Enter на кнопке подтверждения также безопасен.
        QTest.keyClick(overlay.commit_button, Qt.Key.Key_Return)
        assert not overlay.is_busy
        assert git(path, "rev-parse", "HEAD").strip() == head
        if overlay.isHidden():
            action.trigger()
            wait_until(qt_app, lambda: not overlay.isHidden())
            overlay.message_edit.setPlainText(AMEND_MESSAGE)
        overlay.commit_button.click()

        wait_until(qt_app, lambda: window.workspace_page.workspace_data.repository.head_commit != head)
        new_head = git(path, "rev-parse", "HEAD").strip()
        selected = new_head if select_head else parent
        wait_until(
            qt_app,
            lambda: window.selected_commit_hash == selected
            and not panel.staged_files
            and len(panel.unstaged_files) == 1,
        )
        data = window.workspace_page.workspace_data
        assert data.repository.head_commit == new_head
        assert data.ref_labels[new_head]
        assert window.workspace_page.details_panel.current_commit.hash == selected
        assert len(panel.unstaged_files) == 1
        assert overlay.isHidden()
        assert raw_commit_message(git, path) == AMEND_MESSAGE
        assert shown == []
    finally:
        window.close()


def test_gui_amend_reloads_after_timeout_and_serializes_with_stage(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    path = make_repo("gui-amend-timeout")
    configure_author(git, path)
    head = git(path, "rev-parse", "HEAD").strip()
    (path / "untracked.txt").write_text("untracked\n", encoding="utf-8")
    untracked_bytes = (path / "untracked.txt").read_bytes()
    original_amend = GitRepository.amend_commit
    timeout_error = GitTimeoutError(
        120.0, command=("git", "commit", "--amend", "-F", "-")
    )

    def pretend_post_rewrite_timeout(self, *, message, timeout: float) -> None:
        assert timeout == 120.0
        original_amend(self, message=message, timeout=timeout)
        (path / ".git" / "BISECT_LOG").touch()
        raise timeout_error

    monkeypatch.setattr(GitRepository, "amend_commit", pretend_post_rewrite_timeout)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    shown = []
    try:
        monkeypatch.setattr(window, "_show_error", lambda title, exc, **kwargs: shown.append(exc))
        controller = window._controller
        succeeded = []
        controller.commit_succeeded.connect(lambda: succeeded.append(True))
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: len(panel.unstaged_files) == 1)
        window.workspace_page.graph_view.select_commit(head, emit_signal=True)
        menu, action = graph_amend_action(window, head)
        assert action is not None and action.isEnabled()
        action.trigger()
        overlay = window.commit_overlay
        wait_until(qt_app, lambda: not overlay.isHidden())
        assert overlay.message_edit.isEnabled() and not overlay.commit_button.isEnabled()
        overlay.message_edit.setPlainText(AMEND_MESSAGE)
        overlay.commit_button.click()
        assert overlay.is_busy
        assert not controller.stage_files(("untracked.txt",))

        wait_until(qt_app, lambda: window.workspace_page.workspace_data.repository.head_commit != head)
        new_head = git(path, "rev-parse", "HEAD").strip()
        wait_until(
            qt_app,
            lambda: controller.operation_state is not None and len(panel.unstaged_files) == 1
        )
        # A lone BISECT_LOG is incomplete external metadata, not a proven
        # operation. Since v0.8 the safe state is UNKNOWN, never controllable.
        state = controller.operation_state
        assert state.kind is GitOperationKind.UNKNOWN
        assert state.reason == "ambiguous-markers" and not state.is_supported
        assert state.bisect is None
        assert not (state.can_continue or state.can_skip or state.can_abort)
        assert window.selected_commit_hash == new_head
        assert panel.unstaged_files[0].path == "untracked.txt" and not panel.staged_files
        assert overlay.isHidden()
        assert shown == [timeout_error] and succeeded == []
        blocked_menu, blocked_action = graph_amend_action(window, new_head)
        assert blocked_action is not None and not blocked_action.isEnabled()

        # Даже прямой вызов контроллера минует только UI, guard в worker остаётся.
        assert controller.commit("another message", amend_head=new_head)
        wait_until(qt_app, lambda: len(shown) == 2)
        assert isinstance(shown[1], OperationWriteBlockedError)
        assert git(path, "rev-parse", "HEAD").strip() == new_head
        assert (path / ".git" / "BISECT_LOG").read_bytes() == b""
        assert (path / "untracked.txt").read_bytes() == untracked_bytes
    finally:
        window.close()



def test_amend_rechecks_read_only_index_before_writing(make_repo: MakeRepo, git: Git) -> None:
    path = make_repo("amend-read-only")
    configure_author(git, path)
    repository, service = load(path)
    head = repository.head_commit
    service.prepare_amend(repository, head)
    index = path / ".git" / "index"
    index.chmod(S_IREAD)
    try:
        # На POSIX root сохраняет право записи независимо от режима файла.
        if os.access(index, os.W_OK):
            pytest.skip("test process can write to a read-only index")
        with pytest.raises(AmendUnavailableError, match="not_writable"):
            service.amend(repository, head, AMEND_MESSAGE)
    finally:
        index.chmod(S_IREAD | S_IWRITE)
    assert git(path, "rev-parse", "HEAD").strip() == head


# --- R040-04: Revert из графа и общий конфликтный workflow ---


def commit_from_history(path: Path, commit_hash: str) -> Commit:
    return next(
        commit for commit in make_factory()(path).get_history(limit=20)
        if commit.hash == commit_hash
    )


def current_head(git: Git, path: Path) -> str:
    return git(path, "rev-parse", "HEAD").strip()


def revert_action(window: MainWindow, commit_hash: str):
    menu = window.workspace_page.graph_view.build_commit_menu(commit_hash)
    action = next(
        action for action in menu.actions() if action.objectName() == "graph_revert_commit"
    )
    return menu, action


@pytest.mark.parametrize("other_branch", [False, True])
def test_revert_creates_inverse_commit_for_added_modified_and_deleted_files(
    make_repo: MakeRepo, git: Git, other_branch: bool
) -> None:
    path = make_repo("revert-files", commits=2)
    configure_author(git, path)
    if other_branch:
        git(path, "checkout", "-qb", "side")
    (path / "file0.txt").write_text("modified\n", encoding="utf-8")
    (path / "file1.txt").unlink()
    (path / "новый файл.txt").write_text("added\n", encoding="utf-8")
    git(path, "add", "-A", "--", ".")
    git(path, "commit", "-qm", "change three files")
    target = commit_from_history(path, current_head(git, path))
    if other_branch:
        git(path, "checkout", "-q", "main")
        # Те же изменения есть на main в другом коммите; side не предок main.
        git(path, "checkout", "side", "--", "file0.txt", "новый файл.txt")
        git(path, "rm", "-q", "--", "file1.txt")
        git(path, "commit", "-qm", "equivalent changes on main")
    repository, service = load(path)
    before = repository.head_commit
    if other_branch:
        assert before != target.hash
    target_tree = git(path, "show", "-s", "--format=%T", target.hash)
    parent_tree = git(path, "show", "-s", "--format=%T", target.parent_hashes[0])

    snapshot = service.revert(repository, target)

    assert snapshot.state is None and not snapshot.changes
    assert git(path, "rev-parse", "HEAD^").strip() == before
    assert git(path, "show", "-s", "--format=%T", "HEAD") == parent_tree
    assert git(path, "show", "-s", "--format=%T", target.hash) == target_tree
    assert git(path, "log", "-1", "--format=%s").strip() == 'Revert "change three files"'
    assert git(path, "symbolic-ref", "--short", "HEAD").strip() == "main"


def test_revert_rechecks_unborn_head_with_target_on_other_branch(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("revert-unborn", commits=2)
    target = commit_from_history(path, current_head(git, path))
    repository, service = load(path)
    git(path, "symbolic-ref", "HEAD", "refs/heads/unborn")

    with pytest.raises(RevertUnavailableError, match="no_head"):
        service.revert(repository, target)

    assert git(path, "symbolic-ref", "--short", "HEAD").strip() == "unborn"


def test_gui_revert_confirmation_defaults_to_cancel_and_empty_repeat_is_an_error(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch, app_settings
) -> None:
    path = make_repo("gui-revert", commits=2)
    configure_author(git, path)
    target = current_head(git, path)
    dialogs = []
    outcomes = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes,
                     QMessageBox.StandardButton.Yes))

    def confirm(box):
        dialogs.append((box.text(), box.informativeText()))
        assert box.defaultButton() == box.button(QMessageBox.StandardButton.No)
        return next(outcomes)

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    errors = []
    monkeypatch.setattr(window, "_show_error", lambda _title, error: errors.append(error))
    try:
        panel = window.workspace_page.changes_panel
        controller = window._controller
        wait_until(qt_app, lambda: revert_action(window, target)[1].isEnabled())
        menu, action = revert_action(window, target)
        assert action.text() == "Отменить коммит (Revert)"
        action.trigger()
        question, warning = dialogs[0]
        assert target in question and "commit 1" in question
        assert "новый коммит" in warning and "main" in warning
        assert current_head(git, path) == target
        assert git(path, "status", "--porcelain") == ""

        action.trigger()
        wait_until(
            qt_app, lambda: controller.repository.head_commit != target and panel.is_clean
        )
        new_head = current_head(git, path)
        data = window.workspace_page.workspace_data
        assert data.commits[0].hash == new_head
        assert data.ref_labels[new_head]
        assert any(branch.is_current and branch.commit_hash == new_head for branch in data.branches)
        assert controller.operation_state is None and panel.operation_button.isHidden()
        assert errors == []

        menu, action = revert_action(window, target)
        assert action.isEnabled()
        action.trigger()
        wait_until(qt_app, lambda: errors and panel.is_clean and not controller.is_loading)
        assert isinstance(errors[0], GitCommandError) and errors[0].returncode == 1
        assert "nothing to commit" in errors[0].stdout + errors[0].stderr
        assert current_head(git, path) == new_head
        assert not (path / ".git" / "REVERT_HEAD").exists()
        assert controller.operation_state is None and panel.operation_button.isHidden()
        assert not window.operation_dialog.isVisible()
        assert not window.operation_dialog.skip_operation_button.isEnabled()
    finally:
        window.close()


@pytest.mark.parametrize("resolution", ["continue", "abort", "skip-conflict", "skip-empty"])
def test_gui_revert_conflict_uses_existing_operation_workflow(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch, app_settings, resolution: str
) -> None:
    path = make_repo("gui-revert-conflict")
    configure_author(git, path)
    file = path / "file0.txt"
    file.write_text("target\n", encoding="utf-8")
    git(path, "commit", "-qam", "target")
    target = current_head(git, path)
    file.write_text("later\n", encoding="utf-8")
    git(path, "commit", "-qam", "later")
    head = current_head(git, path)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    window.show()
    errors = []
    confirmations = []
    monkeypatch.setattr(window, "_show_error", lambda _title, error: errors.append(error))
    monkeypatch.setattr(
        window, "_confirm_operation", lambda prompt: confirmations.append(prompt) or True
    )
    try:
        panel = window.workspace_page.changes_panel
        controller = window._controller
        wait_until(qt_app, lambda: revert_action(window, target)[1].isEnabled())
        menu, action = revert_action(window, target)
        action.trigger()
        dialog = window.operation_dialog
        wait_until(qt_app, lambda: dialog.isVisible() and panel.conflicted_files
                   and not controller.active_task_names())
        assert errors == []
        assert controller.operation_state.kind is GitOperationKind.REVERT
        assert controller.operation_state.conflicted_paths == (file.name,)
        assert not revert_action(window, target)[1].isEnabled()
        assert not dialog.continue_operation_button.isEnabled()
        assert dialog.abort_operation_button.isEnabled() and dialog.skip_operation_button.isEnabled()
        panel.commit_button.click()
        assert len(errors) == 1 and isinstance(errors.pop(), OperationWriteBlockedError)
        assert window.commit_overlay.isHidden()

        if resolution in {"continue", "skip-empty"}:
            file.write_text("0\n" if resolution == "continue" else "later\n", encoding="utf-8")
            dialog.conflicts_tree.setCurrentItem(dialog.conflicts_tree.topLevelItem(0))
            dialog.mark_resolved_button.click()
            wait_until(qt_app, lambda: not panel.conflicted_files)
        if resolution == "continue":
            assert dialog.continue_operation_button.isEnabled()
            dialog.continue_operation_button.click()
        elif resolution == "abort":
            dialog.abort_operation_button.click()
            assert "Revert" in confirmations[-1].title
        else:
            assert not dialog.continue_operation_button.isEnabled()
            monkeypatch.setattr(
                window, "_confirm_operation", lambda prompt: confirmations.append(prompt) or False
            )
            dialog.skip_operation_button.click()
            assert "Revert" in confirmations[-1].title
            assert controller.operation_state.kind is GitOperationKind.REVERT
            monkeypatch.setattr(window, "_confirm_operation", lambda _prompt: True)
            dialog.skip_operation_button.click()

        wait_until(
            qt_app, lambda: controller.operation_state is None and panel.is_clean
            and not controller.active_task_names() and not dialog.isVisible()
        )
        assert errors == []
        assert not (path / ".git" / "REVERT_HEAD").exists()
        new_head = current_head(git, path)
        assert window.workspace_page.workspace_data.commits[0].hash == new_head
        if resolution == "continue":
            assert new_head != head
            assert git(path, "rev-parse", "HEAD^").strip() == head
            assert file.read_text(encoding="utf-8") == "0\n"
        else:
            assert new_head == head
            assert file.read_text(encoding="utf-8") == "later\n"
    finally:
        window.close()


def test_gui_revert_rejects_root_and_merge_even_when_invoked_directly(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch, app_settings
) -> None:
    path = make_repo("gui-revert-root-merge", commits=2)
    configure_author(git, path)
    root = git(path, "rev-parse", "HEAD^").strip()
    git(path, "branch", "side")
    git(path, "commit", "--allow-empty", "-qm", "main side")
    git(path, "checkout", "-q", "side")
    git(path, "commit", "--allow-empty", "-qm", "side tip")
    git(path, "checkout", "-q", "main")
    git(path, "merge", "--no-ff", "--no-edit", "side")
    merge = current_head(git, path)
    repository, service = load(path)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    errors = []
    monkeypatch.setattr(window, "_show_error", lambda _title, error: errors.append(error))
    try:
        wait_until(qt_app, lambda: window.workspace_page.changes_panel.is_clean)
        for count, (commit_hash, reason, tooltip) in enumerate((
            (root, "root_commit", "корневого"),
            (merge, "merge_commit", "слияния"),
        ), start=1):
            menu, action = revert_action(window, commit_hash)
            assert not action.isEnabled() and tooltip in action.toolTip()
            assert menu.toolTipsVisible()
            assert window._controller.revert(commit_hash)
            wait_until(qt_app, lambda: len(errors) == count
                       and not window._controller.is_loading)
            assert errors[-1].reason == reason
            # Даже модель с подменённым parent count не позволяет запустить Git Revert.
            target = commit_from_history(path, commit_hash)
            with pytest.raises(RevertUnavailableError, match=reason):
                service.revert(repository, replace(target, parent_hashes=("a" * 40,)))
        assert current_head(git, path) == merge
    finally:
        window.close()


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ("unstaged", "dirty_worktree"), ("staged", "dirty_worktree"),
        ("untracked", "dirty_worktree"), ("detached", "detached_head"),
        ("unborn", "no_head"), ("read-only", "not_writable"),
        ("unsupported", None),
    ],
)
def test_gui_revert_checks_repository_and_rechecks_in_worker(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch, app_settings, condition, reason
) -> None:
    path = make_repo("gui-revert-guard", commits=2)
    configure_author(git, path)
    target = current_head(git, path)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    errors = []
    monkeypatch.setattr(window, "_show_error", lambda _title, error: errors.append(error))
    controller = window._controller
    index = path / ".git" / "index"
    try:
        wait_until(qt_app, lambda: revert_action(window, target)[1].isEnabled())
        if condition in {"unstaged", "staged"}:
            (path / "file0.txt").write_text("dirty\n", encoding="utf-8")
            if condition == "staged":
                git(path, "add", "--", "file0.txt")
        elif condition == "untracked":
            (path / "not tracked.txt").touch()
        elif condition == "detached":
            git(path, "checkout", "-q", "--detach")
        elif condition == "unborn":
            git(path, "symbolic-ref", "HEAD", "refs/heads/unborn")
        elif condition == "read-only":
            index.chmod(S_IREAD)
            if os.access(index, os.W_OK):
                pytest.skip("test process can write to a read-only index")
        else:
            (path / ".git" / "BISECT_LOG").touch()

        # Интерфейс ещё показывает снимок, загруженный до изменений на диске.
        assert revert_action(window, target)[1].isEnabled()
        assert controller.revert(target)
        wait_until(qt_app, lambda: errors and not controller.active_task_names())
        if reason is None:
            assert isinstance(errors[0], OperationWriteBlockedError)
        else:
            assert isinstance(errors[0], RevertUnavailableError) and errors[0].reason == reason
        menu, action = revert_action(window, target)
        assert not action.isEnabled() and action.toolTip()
        assert not (path / ".git" / "REVERT_HEAD").exists()
    finally:
        if condition == "read-only":
            index.chmod(S_IREAD | S_IWRITE)
        window.close()


def test_gui_revert_reloads_head_and_operation_state_after_timeout(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch, app_settings
) -> None:
    path = make_repo("gui-revert-timeout", commits=2)
    configure_author(git, path)
    target = current_head(git, path)
    original = GitRepository.revert_commit
    timeout_error = GitTimeoutError(120.0, command=("git", "revert", "--no-edit", target))

    def revert_then_timeout(self, *, commit_hash, timeout):
        assert timeout == 120.0
        original(self, commit_hash=commit_hash, timeout=timeout)
        (path / ".git" / "BISECT_LOG").touch()
        raise timeout_error

    monkeypatch.setattr(GitRepository, "revert_commit", revert_then_timeout)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    monkeypatch.setattr(window, "_confirm_operation", lambda _prompt: True)
    errors = []
    monkeypatch.setattr(window, "_show_error", lambda _title, error: errors.append(error))
    try:
        controller = window._controller
        wait_until(qt_app, lambda: revert_action(window, target)[1].isEnabled())
        menu, action = revert_action(window, target)
        action.trigger()
        assert not controller.stage_files(("file0.txt",))
        wait_until(qt_app, lambda: errors and not controller.active_task_names())
        assert errors == [timeout_error]
        # A lone BISECT_LOG is incomplete external metadata, not a proven
        # operation. Since v0.8 the safe state is UNKNOWN, never controllable.
        state = controller.operation_state
        assert state.kind is GitOperationKind.UNKNOWN
        assert state.reason == "ambiguous-markers" and not state.is_supported
        assert state.bisect is None
        assert not (state.can_continue or state.can_skip or state.can_abort)
        new_head = current_head(git, path)
        assert new_head != target
        data = window.workspace_page.workspace_data
        assert data.repository.head_commit == new_head
        assert data.commits[0].hash == new_head and data.ref_labels[new_head]
        assert window.workspace_page.changes_panel.is_clean
        assert not revert_action(window, target)[1].isEnabled()
        # Bypass the disabled menu and prove the worker fails closed as well.
        assert controller.revert(target)
        wait_until(qt_app, lambda: len(errors) == 2 and not controller.active_task_names())
        assert isinstance(errors[1], OperationWriteBlockedError)
        assert current_head(git, path) == new_head
        assert (path / ".git" / "BISECT_LOG").read_bytes() == b""
        assert window.workspace_page.changes_panel.is_clean
    finally:
        window.close()

# --- R040-05: Cherry-pick из графа ---


def make_cherry_pick_case(make_repo: MakeRepo, git: Git, case: str):
    path = make_repo(f"cherry-pick-{case}", commits=2)
    configure_author(git, path)
    git(path, "checkout", "-qb", "source")
    file = path / ("from source.txt" if case == "clean" else "file0.txt")
    file.write_text("source\n", encoding="utf-8")
    git(path, "add", "--", file.name)
    git(path, "commit", "-qF", "-", stdin="Перенос изменений\n\nОписание.\n\nВторой абзац.\n")
    source = current_head(git, path)
    git(path, "checkout", "-q", "main")
    destination = path / "file0.txt"
    destination.write_text("source\n" if case == "empty" else "destination\n", encoding="utf-8")
    git(path, "commit", "-qam", "destination change")
    return path, source, current_head(git, path), file


def cherry_pick_menu(window: MainWindow, source: str):
    menu = window.workspace_page.graph_view.build_commit_menu(source)
    action = next(
        (item for item in menu.actions() if item.objectName() == "graph_cherry_pick_commit"),
        None,
    )
    menu.aboutToShow.emit()
    return menu, action


def assert_cherry_pick_workspace(window: MainWindow, head: str, source: str) -> None:
    data = window.workspace_page.workspace_data
    assert data.repository.head_commit == head
    assert {head, source} <= {commit.hash for commit in data.commits}
    assert data.ref_labels[head] and data.ref_labels[source]
    assert any(branch.is_current and branch.commit_hash == head for branch in data.branches)
    assert window.workspace_page.graph_view.select_commit(head)
    assert window.workspace_page.graph_view.selected_commit_hash == head


def test_gui_cherry_pick_preserves_message_and_updates_graph_after_confirmation(
    qt_app, make_repo, git, monkeypatch, app_settings
):
    path, source, before, file = make_cherry_pick_case(make_repo, git, "clean")
    outcomes = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    prompts = []

    def confirm(box):
        assert box.defaultButton() == box.button(QMessageBox.StandardButton.No)
        prompts.append((box.text(), box.informativeText()))
        return next(outcomes)

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    try:
        menu, action = cherry_pick_menu(window, source)
        wait_until(qt_app, action.isEnabled)
        assert action.text() == "Применить коммит к текущей ветке (Cherry-pick)"
        action.trigger()
        assert source in prompts[0][0] and "Перенос изменений" in prompts[0][0]
        assert "main" in prompts[0][1]
        assert current_head(git, path) == before and not file.exists()

        action.trigger()
        controller = window._controller
        wait_until(qt_app, lambda: not controller.active_task_names())
        head = current_head(git, path)
        assert head not in (before, source)
        assert git(path, "rev-parse", "HEAD^").strip() == before
        assert git(path, "rev-parse", "source").strip() == source
        repository = make_factory()(path)
        assert repository.get_commit_message(head) == repository.get_commit_message(source)
        assert file.read_text(encoding="utf-8") == "source\n"
        assert_cherry_pick_workspace(window, head, source)
        assert window.workspace_page.changes_panel.is_clean
        assert controller.operation_state is None
        assert not window.operation_dialog.skip_operation_button.isEnabled()
    finally:
        window.close()


def test_gui_cherry_pick_does_not_offer_ancestors_root_or_merge(
    qt_app, make_repo, git, monkeypatch, app_settings
):
    path, source, before, _ = make_cherry_pick_case(make_repo, git, "clean")
    ancestor = git(path, "rev-parse", "HEAD^").strip()
    root = git(path, "rev-parse", "HEAD^^").strip()
    git(path, "merge", "--no-ff", "--no-edit", "source")
    merge = current_head(git, path)
    repository, service = load(path)
    for commit_hash, reason in [(ancestor, "already_ancestor"), (root, "root_commit"),
                                (merge, "merge_commit")]:
        with pytest.raises(CherryPickUnavailableError, match=reason):
            service.cherry_pick(repository, commit_from_history(path, commit_hash))

    window = open_window(qt_app, path, monkeypatch, app_settings)
    try:
        for commit_hash in (root, merge):
            menu, action = cherry_pick_menu(window, commit_hash)
            assert action is None
        for commit_hash in (source, ancestor, before):
            menu, action = cherry_pick_menu(window, commit_hash)
            assert not action.isEnabled()
            wait_until(qt_app, lambda: not action.isVisible())
        assert current_head(git, path) == merge
        assert not (path / ".git" / "CHERRY_PICK_HEAD").exists()
    finally:
        window.close()


@pytest.mark.parametrize("resolution", ["continue", "abort", "skip-empty", "skip-conflict-resolved"])
def test_gui_cherry_pick_uses_common_conflict_and_empty_workflow(
    qt_app, make_repo, git, monkeypatch, app_settings, resolution
):
    empty = resolution == "skip-empty"
    path, source, before, file = make_cherry_pick_case(
        make_repo, git, "empty" if empty else "conflict"
    )
    prompts, errors = [], []
    window = open_window(qt_app, path, monkeypatch, app_settings)
    window.show()
    monkeypatch.setattr(window, "_show_error", lambda _title, error: errors.append(error))
    monkeypatch.setattr(window, "_confirm_operation", lambda prompt: prompts.append(prompt) or True)
    try:
        controller = window._controller
        panel = window.workspace_page.changes_panel
        dialog = window.operation_dialog
        menu, action = cherry_pick_menu(window, source)
        wait_until(qt_app, action.isEnabled)
        action.trigger()
        wait_until(qt_app, lambda: dialog.isVisible() and not controller.active_task_names())
        state = controller.operation_state
        assert state.kind is GitOperationKind.CHERRY_PICK
        assert state.conflicted_paths == (() if empty else (file.name,))
        assert state.can_skip and state.can_abort and not state.can_continue
        assert panel.is_clean if empty else bool(panel.conflicted_files)
        assert current_head(git, path) == before
        assert not dialog.continue_operation_button.isEnabled()
        panel.commit_button.click()
        assert len(errors) == 1 and isinstance(errors.pop(), OperationWriteBlockedError)

        if resolution in {"continue", "skip-conflict-resolved"}:
            content = "resolved\n" if resolution == "continue" else "destination\n"
            file.write_text(content, encoding="utf-8")
            dialog.conflicts_tree.setCurrentItem(dialog.conflicts_tree.topLevelItem(0))
            dialog.mark_resolved_button.click()
            wait_until(qt_app, lambda: not panel.conflicted_files and not controller.active_task_names())
            assert dialog.continue_operation_button.isEnabled() == (resolution == "continue")

        if resolution == "continue":
            dialog.continue_operation_button.click()
        else:
            button = (dialog.abort_operation_button if resolution == "abort"
                      else dialog.skip_operation_button)
            assert button.isEnabled()
            monkeypatch.setattr(
                window, "_confirm_operation", lambda prompt: prompts.append(prompt) or False
            )
            button.click()
            assert "Cherry-pick" in prompts[-1].title
            assert controller.operation_state.kind is GitOperationKind.CHERRY_PICK
            assert not controller.active_task_names()
            monkeypatch.setattr(window, "_confirm_operation", lambda _prompt: True)
            button.click()

        wait_until(qt_app, lambda: not controller.active_task_names() and panel.is_clean)
        assert not errors
        assert controller.operation_state is None and not dialog.isVisible()
        assert not dialog.skip_operation_button.isEnabled()
        assert not (path / ".git" / "CHERRY_PICK_HEAD").exists()
        head = current_head(git, path)
        assert_cherry_pick_workspace(window, head, source)
        if resolution == "continue":
            assert head not in (before, source)
            assert file.read_text(encoding="utf-8") == "resolved\n"
            repository = make_factory()(path)
            assert repository.get_commit_message(head) == repository.get_commit_message(source)
        else:
            assert head == before
            assert file.read_text(encoding="utf-8") == ("source\n" if empty else "destination\n")
    finally:
        window.close()


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ("detached", "detached_head"),
        ("unborn", "no_head"),
        ("staged", "dirty_worktree"),
        ("unstaged", "dirty_worktree"),
        ("untracked", "dirty_worktree"),
        ("read-only", "not_writable"),
        ("operation", None),
    ],
)
def test_gui_cherry_pick_rechecks_live_guards_before_writing(
    qt_app, make_repo, git, monkeypatch, app_settings, condition, reason
):
    path, source, before, _ = make_cherry_pick_case(make_repo, git, "clean")
    window = open_window(qt_app, path, monkeypatch, app_settings)
    errors = []
    monkeypatch.setattr(window, "_show_error", lambda _title, error: errors.append(error))
    index = path / ".git" / "index"
    try:
        menu, action = cherry_pick_menu(window, source)
        wait_until(qt_app, action.isEnabled)
        if condition == "detached":
            git(path, "checkout", "-q", "--detach")
        elif condition == "unborn":
            git(path, "symbolic-ref", "HEAD", "refs/heads/unborn")
        elif condition in {"staged", "unstaged"}:
            (path / "file0.txt").write_text("dirty\n", encoding="utf-8")
            if condition == "staged":
                git(path, "add", "--", "file0.txt")
        elif condition == "untracked":
            (path / "untracked.txt").touch()
        elif condition == "read-only":
            index.chmod(S_IREAD)
            if os.access(index, os.W_OK):
                pytest.skip("test process can write to a read-only index")
        else:
            (path / ".git" / "BISECT_LOG").touch()

        controller = window._controller
        assert controller.cherry_pick(source)
        wait_until(qt_app, lambda: errors and not controller.active_task_names())
        if reason is None:
            assert isinstance(errors[0], OperationWriteBlockedError)
        else:
            assert isinstance(errors[0], CherryPickUnavailableError) and errors[0].reason == reason
        menu, action = cherry_pick_menu(window, source)
        wait_until(qt_app, lambda: not controller.active_task_names())
        assert not action.isEnabled() and action.toolTip()
        assert not (path / ".git" / "CHERRY_PICK_HEAD").exists()
        assert git(path, "rev-parse", "main").strip() == before
    finally:
        if condition == "read-only":
            index.chmod(S_IREAD | S_IWRITE)
        window.close()


@pytest.mark.parametrize("replace_session", [False, True])
def test_gui_cherry_pick_timeout_refreshes_or_ignores_stale_session(
    qt_app, make_repo, git, monkeypatch, app_settings, replace_session
):
    path, source, before, _ = make_cherry_pick_case(make_repo, git, "clean")
    other = make_repo("other") if replace_session else None
    original = GitRepository.cherry_pick_commit
    timeout_error = GitTimeoutError(120.0, command=("git", "cherry-pick", source))
    entered, finish = Event(), Event()

    def cherry_pick_then_timeout(self, *, commit_hash, timeout):
        assert timeout == 120.0
        entered.set()
        assert finish.wait(15)
        original(self, commit_hash=commit_hash, timeout=timeout)
        (path / "created externally.txt").touch()
        raise timeout_error

    monkeypatch.setattr(GitRepository, "cherry_pick_commit", cherry_pick_then_timeout)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    monkeypatch.setattr(window, "_confirm_operation", lambda _prompt: True)
    errors, reloaded_paths = [], []
    monkeypatch.setattr(window, "_show_error", lambda _title, error: errors.append(error))
    try:
        controller = window._controller
        controller.repository_loaded.connect(lambda data: reloaded_paths.append(data.repository.path))
        menu, action = cherry_pick_menu(window, source)
        wait_until(qt_app, action.isEnabled)
        action.trigger()
        assert not controller.stage_files(("file0.txt",))
        wait_until(qt_app, entered.is_set)
        if replace_session:
            controller.open_repository(str(other))
            wait_until(qt_app, lambda: other in reloaded_paths)
        finish.set()
        wait_until(qt_app, lambda: not controller.active_task_names())
        head = current_head(git, path)
        assert head not in (before, source)
        if replace_session:
            assert reloaded_paths == [other]
            assert window.workspace_page.changes_panel.is_clean
            assert not errors
        else:
            assert reloaded_paths == [path]
            assert errors == [timeout_error] and controller.operation_state is None
            assert_cherry_pick_workspace(window, head, source)
            panel = window.workspace_page.changes_panel
            assert [change.path for change in panel.unstaged_files] == ["created externally.txt"]
    finally:
        finish.set()
        window.close()
