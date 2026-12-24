"""GUI-поиск коммитов на реальном Git: overlay, переход и восстановление запроса."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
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

MakeRepo = Callable[..., Path]
Git = Callable[..., str]


def wait_until(
    qt_app,
    predicate: Callable[[], bool],
    *,
    timeout: float = 20.0,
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


def create_commit(git: Git, repo: Path, message: str) -> str:
    git(
        repo,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "--allow-empty", "--cleanup=verbatim", "-F", "-",
        stdin=message,
    )
    return git(repo, "rev-parse", "HEAD").strip()


def open_window(
    qt_app,
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_settings,
    *,
    expected: int = 2,
) -> MainWindow:
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    window = MainWindow(build_controller(), app_settings)
    window.resize(1280, 800)
    window.show()
    window.controller.set_history_limit(2)
    window.start_screen.open_button.click()
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None
        and window.workspace_page.graph_view.commit_count == expected,
    )
    # The initial graph may be visible before status/stash reads complete.
    # Leave those unrelated startup messages out of the search-status check.
    wait_until(qt_app, lambda: not window.controller.active_task_names(), timeout=60)
    return window


def test_search_finds_old_cyrillic_commit_and_reveals_it_on_graph(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    repo = make_repo("gui-search", commits=0)
    oldest = create_commit(git, repo, "Древняя Ошибка оплаты\n")
    for index in range(4):
        create_commit(git, repo, f"latest change {index}\n")
    window = open_window(qt_app, repo, monkeypatch, app_settings)
    overlay = window.search_overlay
    view = window.workspace_page.graph_view
    try:
        window.workspace_page.details_panel.search_button.click()
        qt_app.processEvents()
        assert overlay.isVisible()

        overlay.query_edit.setText("ОШИБКА ОПЛАТЫ")
        overlay.search_button.click()
        wait_until(qt_app, lambda: overlay.result_count == 1)

        item = overlay.results_tree.topLevelItem(0)
        assert oldest.startswith(item.text(0))
        assert item.text(1) == "Древняя Ошибка оплаты"
        assert item.text(5) == "Древняя Ошибка оплаты"

        overlay.results_tree.setCurrentItem(item)
        overlay.show_on_graph_button.click()

        wait_until(
            qt_app,
            lambda: view.commit_count == 5
            and view.selected_commit_hash == oldest
            and window.selected_commit_hash == oldest,
        )
        qt_app.processEvents()

        assert overlay.isHidden(), "окно поиска закрывается после перехода"
        assert window._pending_reveal is None
        assert "показан на графе" in window.statusBar().currentMessage()
        assert window.workspace_page.details_panel.current_commit is not None
    finally:
        window.close()


def test_invalid_queries_do_not_start_git_and_ui_shows_reason(
    qt_app, make_repo: MakeRepo, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    repo = make_repo("gui-search-invalid", commits=1)
    calls: list[str] = []

    def forbidden(self, **kwargs):
        calls.append("called")
        raise AssertionError("Git не должен запускаться для недопустимого запроса")

    monkeypatch.setattr(GitRepository, "search_commits", forbidden)
    window = open_window(
        qt_app, repo, monkeypatch, app_settings, expected=1
    )
    overlay = window.search_overlay
    try:
        window._open_search_overlay()
        qt_app.processEvents()

        overlay.query_edit.setText("   ")
        overlay.search_button.click()
        wait_until(qt_app, lambda: "Введите запрос" in overlay.status_label.text())

        overlay.query_edit.setText("a" * 256 + "b")
        overlay.search_button.click()
        wait_until(
            qt_app, lambda: "слишком длинный" in overlay.status_label.text()
        )

        assert calls == [], "валидация выполняется до запуска Git"
        assert overlay.search_button.isEnabled()
    finally:
        window.close()


def test_escape_closes_overlay_and_query_is_restored(
    qt_app, make_repo: MakeRepo, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    repo = make_repo("gui-search-query", commits=1)
    window = open_window(qt_app, repo, monkeypatch, app_settings, expected=1)
    overlay = window.search_overlay
    try:
        panel = window.workspace_page.details_panel
        panel.search_button.click()
        qt_app.processEvents()
        overlay.query_edit.setText("commit")

        QTest.keyClick(overlay.query_edit, Qt.Key.Key_Escape)
        qt_app.processEvents()
        assert overlay.isHidden()

        panel.search_button.click()
        qt_app.processEvents()
        assert overlay.isVisible()
        assert overlay.query == "commit"
        assert "восстановлен" in overlay.status_label.text()
    finally:
        window.close()


def test_empty_repository_search_is_an_empty_state_not_an_error(
    qt_app, make_repo: MakeRepo, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    repo = make_repo("gui-search-empty", commits=0)
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(repo)
    )
    window = MainWindow(build_controller(), app_settings)
    window.resize(1280, 800)
    window.show()
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    overlay = window.search_overlay
    try:
        window._open_search_overlay()
        qt_app.processEvents()
        overlay.query_edit.setText("anything")
        overlay.search_button.click()

        wait_until(qt_app, lambda: "ничего не найдено" in overlay.status_label.text())

        assert overlay.result_count == 0
        assert window._pending_reveal is None
    finally:
        window.close()
