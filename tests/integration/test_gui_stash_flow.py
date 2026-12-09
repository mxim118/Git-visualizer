"""GUI-integration-тесты вкладки Stash на реальном Git и реальном репозитории."""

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


def configure_identity(git, path: Path) -> None:
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")


def open_window(
    qt_app,
    make_repo,
    git,
    monkeypatch,
    app_settings,
    *,
    name: str,
    commits: int = 1,
) -> tuple[Path, MainWindow]:
    path = make_repo(name, commits=commits)
    configure_identity(git, path)
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    window = MainWindow(build_controller(), app_settings)
    window.start_screen.open_button.click()
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None
        and window.workspace_page.changes_panel.is_clean,
    )
    return path, window


def open_stash_tab(qt_app, window: MainWindow) -> None:
    panel = window.workspace_page.changes_panel
    panel.tabs.setCurrentIndex(1)
    wait_until(qt_app, lambda: panel.stash_panel.is_loaded)


def create_stash_via_ui(
    qt_app, window: MainWindow, message: str
) -> None:
    panel = window.workspace_page.changes_panel
    stash = panel.stash_panel
    stash.message_edit.setText(message)
    assert stash.create_button.isEnabled()
    stash.create_button.click()
    wait_until(
        qt_app,
        lambda: len(panel.stash_entries) == 1 and panel.is_clean,
    )


def test_gui_stash_create_list_and_show_tracked_and_untracked(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings, name="gui-stash-show"
    )
    try:
        (path / "file0.txt").write_text("tracked change\n", encoding="utf-8")
        (path / "staged.txt").write_text("staged content\n", encoding="utf-8")
        git(path, "add", "--", "staged.txt")
        (path / "untracked.txt").write_text("untracked content\n", encoding="utf-8")
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.changes) == 3)

        open_stash_tab(qt_app, window)
        stash = panel.stash_panel
        assert stash.entries == ()
        assert stash.tree.topLevelItem(0).text(0) == "Сохранённых изменений нет"
        assert stash.create_button.isEnabled() is False

        create_stash_via_ui(qt_app, window, "my work")

        assert len(panel.stash_entries) == 1
        entry = panel.stash_entries[0]
        assert "my work" in entry.message
        assert stash.tree.topLevelItem(0).text(1) == entry.message
        assert stash.tree.topLevelItem(0).text(3) == entry.short_hash
        assert panel.tabs.tabText(1) == "Stash (1)"
        assert "Stash сохранён" in window.statusBar().currentMessage()
        # Сохранённые изменения убраны из рабочей директории и индекса.
        assert panel.changes == ()

        stash.tree.setCurrentItem(stash.tree.topLevelItem(0))
        stash.show_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )
        text = window.diff_overlay.diff_view.text
        assert "+tracked change" in text
        assert "+staged content" in text
        assert "+untracked content" in text
        assert "Неотслеживаемые файлы" in text
        assert entry.short_hash in window.diff_overlay.diff_view.base_label.text()
    finally:
        window.close()


def test_gui_stash_apply_keeps_entry(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings, name="gui-stash-apply"
    )
    try:
        (path / "file0.txt").write_text("apply me\n", encoding="utf-8")
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.changes) == 1)
        open_stash_tab(qt_app, window)
        create_stash_via_ui(qt_app, window, "apply work")

        stash = panel.stash_panel
        stash.tree.setCurrentItem(stash.tree.topLevelItem(0))
        assert stash.apply_button.isEnabled()
        stash.apply_button.click()

        wait_until(
            qt_app,
            lambda: len(panel.changes) == 1
            and len(panel.stash_entries) == 1,
        )
        assert panel.changes[0].path == "file0.txt"
        assert (path / "file0.txt").read_text(encoding="utf-8") == "apply me\n"
        assert "Запись оставлена" in stash.status_label.text()
        assert stash.tree.topLevelItemCount() == 1
    finally:
        window.close()


def test_gui_stash_pop_removes_entry_after_success(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings, name="gui-stash-pop"
    )
    try:
        (path / "file0.txt").write_text("pop me\n", encoding="utf-8")
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.changes) == 1)
        open_stash_tab(qt_app, window)
        create_stash_via_ui(qt_app, window, "pop work")

        stash = panel.stash_panel
        stash.tree.setCurrentItem(stash.tree.topLevelItem(0))
        stash.pop_button.click()

        wait_until(
            qt_app,
            lambda: not panel.stash_entries and len(panel.changes) == 1,
        )
        assert (path / "file0.txt").read_text(encoding="utf-8") == "pop me\n"
        assert panel.stash_entries == ()
        assert "удалён" in stash.status_label.text()
    finally:
        window.close()


def test_gui_stash_clean_tree_gate_and_drop_confirmation(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings, name="gui-stash-drop"
    )
    try:
        (path / "file0.txt").write_text("drop me\n", encoding="utf-8")
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.changes) == 1)
        open_stash_tab(qt_app, window)
        create_stash_via_ui(qt_app, window, "drop work")
        status_before = git(path, "status", "--porcelain")

        stash = panel.stash_panel
        stash.tree.setCurrentItem(stash.tree.topLevelItem(0))
        (path / "dirty.txt").write_text("dirty\n", encoding="utf-8")
        panel.refresh_button.click()
        wait_until(qt_app, lambda: panel.changes)
        assert stash.apply_button.isEnabled() is False
        assert stash.pop_button.isEnabled() is False
        assert "сохраните или уберите" in stash.apply_button.toolTip()

        (path / "dirty.txt").unlink()
        panel.refresh_button.click()
        wait_until(qt_app, lambda: panel.is_clean)
        assert stash.apply_button.isEnabled() is True
        assert stash.pop_button.isEnabled() is True

        confirmations: list[str] = []

        def cancel(entry) -> bool:
            confirmations.append(entry.message)
            return False

        monkeypatch.setattr(window, "_confirm_stash_drop", cancel)
        stash.drop_button.click()
        qt_app.processEvents()
        assert len(panel.stash_entries) == 1
        assert confirmations

        def confirm(entry) -> bool:
            confirmations.append(entry.message)
            return True

        monkeypatch.setattr(window, "_confirm_stash_drop", confirm)
        stash.drop_button.click()
        wait_until(
            qt_app,
            lambda: "удалена" in stash.status_label.text()
            and panel.stash_entries == (),
        )
        # Drop не меняет индекс и рабочую директорию.
        assert git(path, "status", "--porcelain") == status_before == ""
        assert (path / "file0.txt").read_text(encoding="utf-8") == "0\n"
    finally:
        window.close()


def test_gui_stash_unborn_repository_shows_reason(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app,
        make_repo,
        git,
        monkeypatch,
        app_settings,
        name="gui-stash-unborn",
        commits=0,
    )
    try:
        open_stash_tab(qt_app, window)
        stash = window.workspace_page.changes_panel.stash_panel

        stash.message_edit.setText("work")
        assert stash.create_button.isEnabled() is False
        assert "первый коммит" in stash.hint_label.text()
        assert "первый коммит" in stash.create_button.toolTip()
    finally:
        window.close()


def test_gui_stash_stale_selector_applies_correct_entry(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings, name="gui-stash-stale"
    )
    try:
        (path / "file0.txt").write_text("first stash\n", encoding="utf-8")
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.changes) == 1)
        open_stash_tab(qt_app, window)
        create_stash_via_ui(qt_app, window, "first")
        stash = panel.stash_panel
        stash.tree.setCurrentItem(stash.tree.topLevelItem(0))
        first_hash = panel.stash_entries[0].commit_hash

        # Снаружи появляется новая запись: selector сохранённой записи сдвигается.
        (path / "external.txt").write_text("external stash\n", encoding="utf-8")
        git(path, "stash", "push", "--include-untracked", "--message", "external")
        assert git(path, "status", "--porcelain") == ""

        stash.apply_button.click()
        wait_until(
            qt_app,
            lambda: len(panel.changes) == 1
            and len(panel.stash_entries) == 2,
        )
        assert panel.changes[0].path == "file0.txt"
        assert (path / "file0.txt").read_text(encoding="utf-8") == "first stash\n"
        assert not (path / "external.txt").exists()
        # Устойчивый hash первой записи по-прежнему в списке.
        assert first_hash in {entry.commit_hash for entry in panel.stash_entries}
    finally:
        window.close()
