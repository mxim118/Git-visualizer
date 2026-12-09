"""GUI/offscreen-тесты незавершённой Git-операции в существующей ChangesPanel."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest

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
from git_visualizer.application.services.remote_service import RemoteService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.domain.models import GitOperationKind
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.windows.main_window import MainWindow

MakeRepo = Callable[..., Path]
Git = Callable[..., str]


def wait_until(qt_app, predicate: Callable[[], bool], *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("условие не выполнилось за отведённое время")
        qt_app.processEvents()
        time.sleep(0.01)
    qt_app.processEvents()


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


def configure(git: Git, path: Path) -> None:
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")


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


def start_conflicted_merge(git: Git, path: Path) -> None:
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


def open_window(qt_app, app_settings, path: Path) -> MainWindow:
    window = MainWindow(build_controller(), app_settings)
    window._controller.open_repository(str(path))
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None
        and window.workspace_page.changes_panel.operation_state is not None,
    )
    return window


def test_merge_banner_conflicts_and_blocked_actions(
    qt_app, app_settings, make_repo: MakeRepo, git: Git, monkeypatch
) -> None:
    path = make_repo("gui-op-merge", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    window = open_window(qt_app, app_settings, path)
    try:
        panel = window.workspace_page.changes_panel
        shown_errors: list[BaseException] = []
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda _title, error, **_kwargs: shown_errors.append(error),
        )
        state = panel.operation_state
        assert state is not None
        assert state.kind is GitOperationKind.MERGE
        assert not panel.operation_group.isHidden()
        assert "Слияние" in panel.operation_title_label.text()
        assert not panel.conflicts_group.isHidden()
        assert panel.conflicts_tree.topLevelItem(0).text(0) == "a.txt"
        assert "UU" in panel.conflicts_tree.topLevelItem(0).text(1)
        assert panel.continue_operation_button.isEnabled() is False
        assert panel.skip_operation_button.isEnabled() is False
        assert panel.abort_operation_button.isEnabled() is True
        # Все существующие действия записи панели заблокированы; Diff доступен.
        assert panel.stage_all_button.isEnabled() is False
        assert panel.unstage_all_button.isEnabled() is False
        assert panel.commit_button.isEnabled() is False
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        assert panel.stage_button.isEnabled() is False
        assert panel.diff_button.isEnabled() is True
        # Компоновка панелей не изменилась.
        assert panel.splitter.count() == 2
        assert window.workspace_page.main_splitter.count() == 2

        # Прямой вызов контроллера тоже блокируется Application-проверкой.
        failures = []
        window._controller.changes_operation_failed.connect(failures.append)
        changed = panel.changes[0]
        assert window._controller.stage_file(changed) is True
        wait_until(qt_app, lambda: bool(failures))
        assert failures[0].exception.__class__.__name__ == "OperationWriteBlockedError"
        assert shown_errors and shown_errors[0] is failures[0].exception
    finally:
        window.close()


def test_mark_resolved_then_continue_finishes_merge(
    qt_app, app_settings, make_repo: MakeRepo, git: Git, monkeypatch
) -> None:
    path = make_repo("gui-op-continue", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    window = open_window(qt_app, app_settings, path)
    try:
        panel = window.workspace_page.changes_panel

        class FakeMenu:
            def __init__(self, _parent) -> None:
                self._action = None

            def addAction(self, _text):  # noqa: N802
                self._action = object()
                return self._action

            def exec(self, _position):  # noqa: A003
                return self._action

        import git_visualizer.presentation.widgets.changes_panel as changes_module

        monkeypatch.setattr(changes_module, "QMenu", FakeMenu)
        item = panel.conflicts_tree.topLevelItem(0)
        panel._show_conflicts_menu(panel.conflicts_tree.visualItemRect(item).center())

        wait_until(qt_app, lambda: panel.operation_state is not None
                   and panel.operation_state.conflicted_paths == ())
        assert panel.continue_operation_button.isEnabled() is True

        panel.continue_operation_button.click()
        wait_until(
            qt_app,
            lambda: window._controller.operation_state is None
            and panel.operation_group.isHidden(),
        )
        assert git(path, "log", "-1", "--format=%s").strip().startswith("Merge")
        assert not (path / ".git" / "MERGE_HEAD").exists()
        # После завершения операции обычные действия снова доступны.
        wait_until(qt_app, lambda: panel.commit_button.isEnabled() or not panel.changes)
    finally:
        window.close()


def test_abort_requires_confirmation_and_restores_state(
    qt_app, app_settings, make_repo: MakeRepo, git: Git, monkeypatch
) -> None:
    path = make_repo("gui-op-abort", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    before = git(path, "rev-parse", "HEAD").strip()
    window = open_window(qt_app, app_settings, path)
    try:
        panel = window.workspace_page.changes_panel
        asked: list[object] = []
        monkeypatch.setattr(
            window,
            "_confirm_operation",
            lambda confirmation: asked.append(confirmation) or True,
        )
        panel.abort_operation_button.click()

        wait_until(
            qt_app,
            lambda: window._controller.operation_state is None
            and panel.operation_group.isHidden(),
        )
        assert asked
        assert git(path, "rev-parse", "HEAD").strip() == before
        assert not (path / ".git" / "MERGE_HEAD").exists()
    finally:
        window.close()


def test_empty_cherry_pick_offers_skip_not_continue(
    qt_app, app_settings, make_repo: MakeRepo, git: Git, monkeypatch
) -> None:
    path = make_repo("gui-op-empty-cherry", commits=1)
    configure(git, path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    commit_all(git, path, "base")
    git(path, "checkout", "-q", "-b", "side")
    (path / "a.txt").write_text("base\nextra\n", encoding="utf-8")
    target = commit_all(git, path, "side")
    git(path, "checkout", "-q", "main")
    (path / "a.txt").write_text("base\nextra\n", encoding="utf-8")
    commit_all(git, path, "main")
    subprocess.run(
        ["git", "cherry-pick", target],
        cwd=path,
        capture_output=True,
        text=True,
    )
    before = git(path, "rev-parse", "HEAD").strip()
    window = open_window(qt_app, app_settings, path)
    try:
        panel = window.workspace_page.changes_panel
        assert panel.operation_state is not None
        assert panel.operation_state.kind is GitOperationKind.CHERRY_PICK
        assert panel.continue_operation_button.isEnabled() is False
        assert panel.skip_operation_button.isEnabled() is True
        monkeypatch.setattr(window, "_confirm_operation", lambda _c: True)

        panel.skip_operation_button.click()
        wait_until(
            qt_app,
            lambda: window._controller.operation_state is None
            and panel.operation_group.isHidden(),
        )
        assert git(path, "rev-parse", "HEAD").strip() == before
    finally:
        window.close()


def test_unsupported_rebase_warns_and_blocks_write_actions(
    qt_app, app_settings, make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("gui-op-rebase", commits=1)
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
    window = open_window(qt_app, app_settings, path)
    try:
        panel = window.workspace_page.changes_panel
        assert panel.operation_state is not None
        assert panel.operation_state.kind is GitOperationKind.UNSUPPORTED
        assert "Неподдерживаемая" in panel.operation_title_label.text()
        assert "Rebase" in panel.operation_details_label.text()
        assert panel.continue_operation_button.isHidden()
        assert panel.skip_operation_button.isHidden()
        assert panel.abort_operation_button.isHidden()
        assert panel.stage_all_button.isEnabled() is False
        # Read-only обновление остаётся доступным.
        assert panel.refresh_button.isEnabled() is True
    finally:
        window.close()
        subprocess.run(
            ["git", "rebase", "--abort"],
            cwd=path,
            capture_output=True,
            text=True,
        )


def test_operation_banner_is_restored_after_reopen(
    qt_app, app_settings, make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("gui-op-reopen", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    first = open_window(qt_app, app_settings, path)
    try:
        assert first.workspace_page.changes_panel.operation_state is not None
    finally:
        first.close()

    second = open_window(qt_app, app_settings, path)
    try:
        panel = second.workspace_page.changes_panel
        assert panel.operation_state is not None
        assert not panel.operation_group.isHidden()
    finally:
        second.close()
