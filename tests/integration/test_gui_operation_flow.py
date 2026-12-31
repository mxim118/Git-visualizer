"""GUI/offscreen-тесты окна незавершённой Git-операции."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from git_visualizer.application.errors import OperationWriteBlockedError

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
    window.show()
    window._controller.open_repository(str(path))
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None
        and window.workspace_page.changes_panel.operation_state is not None,
    )
    return window


def test_operation_dialog_opens_above_graph_and_blocked_actions_show_popups(
    qt_app, app_settings, make_repo: MakeRepo, git: Git, monkeypatch
) -> None:
    path = make_repo("gui-op-merge", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    window = open_window(qt_app, app_settings, path)
    try:
        workspace = window.workspace_page
        panel = workspace.changes_panel
        dialog = window.operation_dialog
        qt_app.processEvents()
        camera = workspace.graph_view.capture_camera()
        graph_geometry = workspace.graph_view.geometry()

        assert panel.operation_state.kind is GitOperationKind.MERGE
        assert workspace.operation_button.isVisible()
        assert not dialog.isVisible()
        workspace.operation_button.click()
        assert dialog.isVisible()
        assert dialog.parentWidget() is window
        assert not dialog.isModal()
        assert workspace.graph_view.isVisible()
        assert workspace.graph_view.capture_camera() == camera
        assert workspace.graph_view.geometry() == graph_geometry
        assert "Слияние" in dialog.operation_title_label.text()
        assert dialog.conflicts_tree.topLevelItem(0).text(0) == "a.txt"
        assert "UU" in dialog.conflicts_tree.topLevelItem(0).text(1)
        assert not dialog.continue_operation_button.isEnabled()
        assert not dialog.skip_operation_button.isEnabled()
        assert dialog.abort_operation_button.isEnabled()

        assert dialog.close()
        assert not dialog.isVisible()
        messages: list[tuple[str, str]] = []

        def capture_message(box: QMessageBox) -> int:
            messages.append((box.windowTitle(), box.text()))
            return QMessageBox.StandardButton.Ok

        monkeypatch.setattr(QMessageBox, "exec", capture_message)
        workspace.changes_button.click()
        assert panel.operation_button.isVisible() and workspace.operation_button.isHidden()
        panel.stage_all_button.click()
        window.workspace_page.branch_create_requested.emit("blocked", None)
        assert len(messages) == 2
        for title, message in messages:
            assert title == "Действие заблокировано"
            assert "Слияние" in message and "Конфликты" in message
        assert not dialog.isVisible()
        assert "blocked" not in git(path, "branch", "--list")
        assert "UU a.txt" in git(path, "status", "--short")

        # Прямой вызов контроллера также блокируется проверкой перед Git.
        failures = []
        window._controller.changes_operation_failed.connect(failures.append)
        assert window._controller.stage_file(panel.changes[0]) is True
        wait_until(qt_app, lambda: bool(failures))
        assert isinstance(failures[0].exception, OperationWriteBlockedError)
        assert messages[-1] == messages[0]
        assert len(messages) == 3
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

        panel.operation_button.click()
        dialog = window.operation_dialog
        dialog.conflicts_tree.setCurrentItem(dialog.conflicts_tree.topLevelItem(0))
        dialog.mark_resolved_button.click()

        wait_until(qt_app, lambda: panel.operation_state is not None
                   and panel.operation_state.conflicted_paths == ())
        assert dialog.continue_operation_button.isEnabled()
        assert dialog.conflicts_tree.topLevelItemCount() == 0
        assert dialog.isVisible()

        dialog.continue_operation_button.click()
        wait_until(
            qt_app,
            lambda: window._controller.operation_state is None
            and panel.operation_button.isHidden()
            and not window.operation_dialog.isVisible(),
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
        panel.operation_button.click()
        window.operation_dialog.abort_operation_button.click()

        wait_until(
            qt_app,
            lambda: window._controller.operation_state is None
            and panel.operation_button.isHidden()
            and not window.operation_dialog.isVisible(),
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
        panel.operation_button.click()
        dialog = window.operation_dialog
        assert not dialog.continue_operation_button.isEnabled()
        assert dialog.skip_operation_button.isEnabled()
        monkeypatch.setattr(window, "_confirm_operation", lambda _c: True)

        dialog.skip_operation_button.click()
        wait_until(
            qt_app,
            lambda: window._controller.operation_state is None
            and panel.operation_button.isHidden()
            and not window.operation_dialog.isVisible(),
        )
        assert git(path, "rev-parse", "HEAD").strip() == before
    finally:
        window.close()


def test_ordinary_rebase_offers_operations_but_blocks_other_write_actions(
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
        assert panel.operation_state.kind is GitOperationKind.REBASE
        panel.operation_button.click()
        dialog = window.operation_dialog
        wait_until(qt_app, dialog.abort_operation_button.isEnabled)
        assert "Перебазирование" in dialog.operation_title_label.text()
        assert "main" in dialog.operation_title_label.text()
        assert not dialog.continue_operation_button.isEnabled()
        assert dialog.skip_operation_button.isEnabled()
        assert dialog.mark_resolved_button.isVisible()
        assert panel.writes_blocked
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


def test_operation_dialog_is_available_after_reopen(
    qt_app, app_settings, make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("gui-op-reopen", commits=1)
    configure(git, path)
    start_conflicted_merge(git, path)
    first = open_window(qt_app, app_settings, path)
    try:
        first.workspace_page.operation_button.click()
        assert first.operation_dialog.isVisible()
        first.controller.close_repository()
        assert not first.operation_dialog.isVisible()
        assert first.workspace_page.changes_panel.operation_button.isHidden()
        assert first.workspace_page.operation_button.isHidden()
        assert first.operation_dialog.conflicts_tree.topLevelItemCount() == 0
    finally:
        first.close()

    second = open_window(qt_app, app_settings, path)
    try:
        panel = second.workspace_page.changes_panel
        assert panel.operation_state is not None
        assert second.workspace_page.operation_button.isVisible()
        assert not second.operation_dialog.isVisible()
        second.workspace_page.operation_button.click()
        assert second.operation_dialog.isVisible()
    finally:
        second.close()
