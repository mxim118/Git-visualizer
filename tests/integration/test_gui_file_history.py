"""GUI/offscreen-тесты истории файла на реальном Git (FR-HIST-10)."""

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

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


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


def history_action_for(details, path: str):
    change = next(change for change in details.files if change.path == path)
    menu = details.build_files_menu(change)
    return next(
        action for action in menu.actions() if action.text() == "История файла"
    )


def select_commit(qt_app, window: MainWindow, commit_hash: str) -> None:
    window.workspace_page.graph_view.commit_selected.emit(commit_hash)
    wait_until(
        qt_app,
        lambda: window.workspace_page.details_panel.current_commit is not None
        and window.workspace_page.details_panel.current_commit.hash == commit_hash,
    )


def open_repository_window(qt_app, path: Path, monkeypatch, app_settings) -> MainWindow:
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    controller = build_controller()
    window = MainWindow(controller, app_settings)
    window.show()
    window.start_screen.open_button.click()
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None
        and window.workspace_page.graph_view.commit_count > 0,
    )
    return window


def test_gui_file_history_opens_lists_entries_and_opens_diff(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path = make_repo("gui-file-history", commits=1)
    (path / "file0.txt").write_text("one\n", encoding="utf-8")
    commit_all(git, path, "edit file")
    git(path, "mv", "--", "file0.txt", "renamed file.txt")
    commit_all(git, path, "rename file")
    (path / "renamed file.txt").write_text("two\n", encoding="utf-8")
    final_hash = commit_all(git, path, "edit renamed")
    window = open_repository_window(qt_app, path, monkeypatch, app_settings)
    overlay = window.file_history_overlay
    details = window.workspace_page.details_panel
    try:
        select_commit(qt_app, window, final_hash)
        wait_until(qt_app, lambda: bool(details.files))

        action = history_action_for(details, "renamed file.txt")
        assert action.isEnabled()
        action.trigger()
        # Состояние загрузки появляется до ответа фоновой задачи.
        assert overlay.is_loading
        wait_until(qt_app, lambda: not overlay.is_loading and bool(overlay.entries))

        assert not overlay.isHidden()
        assert overlay.path == "renamed file.txt"
        assert overlay.entries_tree.topLevelItemCount() == len(overlay.entries)
        subjects = [
            overlay.entries_tree.topLevelItem(index).text(3)
            for index in range(overlay.entries_tree.topLevelItemCount())
        ]
        assert subjects[0] == "edit renamed"
        assert "rename file" in subjects
        assert "edit file" in subjects
        rename_row = next(
            overlay.entries_tree.topLevelItem(index)
            for index in range(overlay.entries_tree.topLevelItemCount())
            if overlay.entries_tree.topLevelItem(index).text(3) == "rename file"
        )
        assert rename_row.text(4) == "переименован"
        assert rename_row.text(5) == "file0.txt → renamed file.txt"

        overlay.entries_tree.setCurrentItem(rename_row)
        overlay.open_diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )
        header = window.diff_overlay.diff_view.header_label.text()
        base_text = window.diff_overlay.diff_view.base_label.text()
        assert "renamed file.txt" in header
        assert "Исторический diff" in base_text
        assert "rename from file0.txt" in window.diff_overlay.diff_view.text

        window.diff_overlay.close_button.click()
        qt_app.processEvents()
        assert window.diff_overlay.isHidden()
        assert not overlay.isHidden()

        overlay.close_button.click()
        qt_app.processEvents()
        assert overlay.isHidden()
    finally:
        window.close()


def test_gui_merge_history_entry_and_invalidation(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path = make_repo("gui-file-history-merge", commits=1)
    (path / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    base = commit_all(git, path, "prepare merge")
    git(path, "checkout", "-qb", "side", base)
    (path / "a.txt").write_text("SIDE\ntwo\nthree\n", encoding="utf-8")
    commit_all(git, path, "side edit")
    git(path, "checkout", "-q", "main")
    (path / "a.txt").write_text("one\ntwo\nMAIN\n", encoding="utf-8")
    commit_all(git, path, "main edit")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "merge", "-q", "--no-ff", "side", "-m", "merge side",
    )
    merge_hash = git(path, "rev-parse", "HEAD").strip()
    window = open_repository_window(qt_app, path, monkeypatch, app_settings)
    overlay = window.file_history_overlay
    details = window.workspace_page.details_panel
    try:
        select_commit(qt_app, window, merge_hash)
        wait_until(qt_app, lambda: bool(details.files))

        history_action_for(details, "a.txt").trigger()
        wait_until(qt_app, lambda: not overlay.is_loading and bool(overlay.entries))

        merge_row = overlay.entries_tree.topLevelItem(0)
        assert overlay.entries[0].commit.hash == merge_hash
        assert merge_row.text(4) == "изменён"
        assert overlay.entries_tree.topLevelItemCount() == len(overlay.entries)

        # Выбор записи открывает исторический diff с коммитом и базой.
        overlay.entries_tree.setCurrentItem(merge_row)
        overlay.open_diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )
        base_text = window.diff_overlay.diff_view.base_label.text()
        assert merge_hash[:7] in base_text
        first_parent = overlay.entries[0].commit.parent_hashes[0]
        assert first_parent[:7] in base_text
        window.diff_overlay.close_button.click()
        qt_app.processEvents()

        # Смена стартового коммита отменяет открытую историю.
        older = next(
            commit
            for commit in window.workspace_page.workspace_data.commits
            if commit.hash != merge_hash
        )
        select_commit(qt_app, window, older.hash)
        wait_until(qt_app, lambda: overlay.isHidden())

        # Закрытие репозитория также отменяет историю.
        select_commit(qt_app, window, merge_hash)
        wait_until(qt_app, lambda: bool(details.files))
        history_action_for(details, "a.txt").trigger()
        wait_until(qt_app, lambda: not overlay.is_loading and bool(overlay.entries))
        window.controller.close_repository()
        qt_app.processEvents()
        assert overlay.isHidden()
    finally:
        window.close()


def test_gui_file_diff_opens_from_the_file_context_menu(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path = make_repo("gui-file-diff-menu", commits=1)
    (path / "file0.txt").write_text("changed\n", encoding="utf-8")
    final_hash = commit_all(git, path, "edit file")
    window = open_repository_window(qt_app, path, monkeypatch, app_settings)
    details = window.workspace_page.details_panel
    try:
        select_commit(qt_app, window, final_hash)
        wait_until(qt_app, lambda: bool(details.files))

        change = next(
            change for change in details.files if change.path == "file0.txt"
        )
        menu = details.build_files_menu(change)
        diff_action = next(
            action for action in menu.actions() if action.text() == "Diff"
        )
        assert diff_action.isEnabled()
        diff_action.trigger()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )

        assert "+changed" in window.diff_overlay.diff_view.text
        assert "file0.txt" in window.diff_overlay.diff_view.header_label.text()
        assert details.selected_file is not None
        assert details.selected_file.path == "file0.txt"
    finally:
        window.close()
