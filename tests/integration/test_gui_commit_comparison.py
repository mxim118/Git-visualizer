"""GUI/offscreen integration сравнения коммитов A/B на реальном Git."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtWidgets import QFileDialog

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
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.windows.main_window import MainWindow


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


def build_controller() -> RepositoryController:
    runner = GitRunner()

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


def menu_action(view, commit_hash: str, text: str):
    return next(
        action
        for action in view.build_commit_menu(commit_hash).actions()
        if action.text() == text
    )


def test_gui_compare_commits_list_diff_reset_and_repository_change(
    qt_app,
    make_repo,
    git,
    monkeypatch,
    app_settings,
) -> None:
    path = make_repo("gui-comparison", commits=1)
    (path / "file0.txt").write_text("changed\n", encoding="utf-8")
    (path / "new.txt").write_text("new\n", encoding="utf-8")
    (path / "image.bin").write_bytes(b"\x00\x01\x02")
    git(path, "add", "-A")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", "second",
    )
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    controller = build_controller()
    window = MainWindow(controller, app_settings)
    try:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.graph_view.commit_count == 2,
        )
        data = window.workspace_page.workspace_data
        assert data is not None
        base = next(commit for commit in data.commits if commit.subject == "commit 0")
        target = next(commit for commit in data.commits if commit.subject == "second")
        view = window.workspace_page.graph_view
        top_bar = window.workspace_page.top_bar
        overlay = window.comparison_overlay

        menu_action(view, base.hash, "Выбрать как A").trigger()
        qt_app.processEvents()
        assert not top_bar.compare_base_indicator.isHidden()
        assert top_bar.compare_base_label.text() == f"A: {base.short_hash}"

        # На узле A сравнение с собой недоступно; на другом узле — доступно.
        assert (
            menu_action(view, base.hash, "Сравнить с A").isEnabled() is False
        )
        compare_action = menu_action(view, target.hash, "Сравнить с A")
        assert compare_action.isEnabled() is True
        compare_action.trigger()
        wait_until(qt_app, lambda: overlay.comparison is not None)

        assert not overlay.isHidden()
        assert "A (base): " + base.short_hash in overlay.base_label.text()
        assert "B (target): " + target.short_hash in overlay.target_label.text()
        assert overlay.files_tree.topLevelItemCount() == 3
        assert "Файлов: 3" in overlay.summary_label.text()
        assert "Бинарных файлов: 1" in overlay.summary_label.text()

        row = next(
            overlay.files_tree.topLevelItem(index)
            for index in range(overlay.files_tree.topLevelItemCount())
            if overlay.files_tree.topLevelItem(index).text(0) == "file0.txt"
        )
        overlay.files_tree.setCurrentItem(row)
        overlay.open_diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )
        base_text = window.diff_overlay.diff_view.base_label.text()
        header = window.diff_overlay.diff_view.header_label.text()
        assert "A → B" in base_text
        assert base.short_hash in base_text
        assert target.short_hash in base_text
        assert "A (" in header and "B (" in header
        assert "родител" not in base_text.lower()
        assert "родител" not in header.lower()
        assert "-0" in window.diff_overlay.diff_view.text
        assert "+changed" in window.diff_overlay.diff_view.text

        window.diff_overlay.close_button.click()
        qt_app.processEvents()
        assert window.diff_overlay.isHidden()
        assert not overlay.isHidden(), "закрытие diff возвращает к списку сравнения"

        overlay.close_button.click()
        qt_app.processEvents()
        assert overlay.isHidden()
        assert not top_bar.compare_base_indicator.isHidden(), "A сохраняется"
        assert view.compare_base_hash == base.hash

        top_bar.compare_base_reset_button.click()
        qt_app.processEvents()
        assert top_bar.compare_base_indicator.isHidden()
        assert view.compare_base_hash is None
        assert overlay.isHidden()

        menu_action(view, base.hash, "Выбрать как A").trigger()
        qt_app.processEvents()
        controller.close_repository()
        qt_app.processEvents()
        assert top_bar.compare_base_indicator.isHidden()
        assert view.compare_base_hash is None
        assert overlay.isHidden()
    finally:
        window.close()


def test_gui_equal_trees_show_empty_comparison(
    qt_app,
    make_repo,
    git,
    monkeypatch,
    app_settings,
) -> None:
    path = make_repo("gui-comparison-empty", commits=1)
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "--allow-empty", "-m", "empty",
    )
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    controller = build_controller()
    window = MainWindow(controller, app_settings)
    try:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.graph_view.commit_count == 2,
        )
        data = window.workspace_page.workspace_data
        assert data is not None
        base = next(commit for commit in data.commits if commit.subject == "commit 0")
        empty = next(commit for commit in data.commits if commit.subject == "empty")
        view = window.workspace_page.graph_view
        overlay = window.comparison_overlay

        menu_action(view, base.hash, "Выбрать как A").trigger()
        menu_action(view, empty.hash, "Сравнить с A").trigger()
        wait_until(qt_app, lambda: overlay.comparison is not None)

        assert overlay.files_tree.topLevelItemCount() == 0
        assert overlay.summary_label.text() == "Изменений нет"
        assert not overlay.open_diff_button.isEnabled()
    finally:
        window.close()
