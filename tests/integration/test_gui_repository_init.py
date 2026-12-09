"""GUI-сценарий Init Repository на настоящем Git (FR-REPO-08, решение 60)."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox

from git_visualizer.application.errors import (
    InitAlreadyRepositoryError,
    InitPathInvalidError,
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


def patch_folder_dialog(
    monkeypatch: pytest.MonkeyPatch, path: Path
) -> None:
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )


def created_repository_path(window: MainWindow) -> Path | None:
    data = window.workspace_page.workspace_data
    return None if data is None else data.repository.path


def test_gui_create_repository_in_empty_folder(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    target = tmp_path / "empty-gui"
    target.mkdir()
    patch_folder_dialog(monkeypatch, target)
    window = MainWindow(build_controller(), app_settings)

    try:
        window.start_screen.create_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        data = window.workspace_page.workspace_data
        assert data is not None
        assert data.repository.path.samefile(target)
        assert data.repository.is_unborn
        assert data.repository.head_commit is None
        assert (target / ".git").is_dir()
        assert {entry.name for entry in target.iterdir()} == {".git"}
        assert window.stack.currentWidget() is window.workspace_page
        assert "Репозиторий создан" in window.statusBar().currentMessage()
        assert str(target) in window.start_screen.recent_repositories
        assert window.start_screen.create_button.isEnabled()
    finally:
        window.close()


def test_gui_create_repository_in_non_empty_folder_after_confirmation(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    target = tmp_path / "existing-gui"
    target.mkdir()
    (target / "README.md").write_text("# Данные\n", encoding="utf-8")
    (target / "binary.bin").write_bytes(bytes(range(64)))
    before = {
        path.name: path.read_bytes()
        for path in target.iterdir()
        if path.is_file()
    }
    patch_folder_dialog(monkeypatch, target)
    confirmations: list[str] = []

    def confirm(box: QMessageBox) -> int:
        confirmations.append(box.text())
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    window = MainWindow(build_controller(), app_settings)

    try:
        window.start_screen.create_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        data = window.workspace_page.workspace_data
        assert data is not None
        assert data.repository.path.samefile(target)
        assert data.repository.is_unborn
        assert confirmations and str(target) in confirmations[0]
        assert "не будут удалены" in confirmations[0]
        assert {
            path.name: path.read_bytes()
            for path in target.iterdir()
            if path.is_file()
        } == before
        assert (target / ".git").is_dir()
    finally:
        window.close()


def test_gui_create_repository_cancel_confirmation_changes_nothing(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    target = tmp_path / "cancel-gui"
    target.mkdir()
    (target / "keep.txt").write_text("сохранить", encoding="utf-8")
    patch_folder_dialog(monkeypatch, target)
    confirmations: list[str] = []

    def cancel(box: QMessageBox) -> int:
        confirmations.append(box.text())
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "exec", cancel)
    window = MainWindow(build_controller(), app_settings)

    try:
        window.start_screen.create_button.click()
        wait_until(qt_app, lambda: bool(confirmations))

        assert str(target) in confirmations[0]
        assert not (target / ".git").exists()
        assert (target / "keep.txt").read_text(encoding="utf-8") == "сохранить"
        assert window.stack.currentWidget() is window.start_screen
        assert window.workspace_page.workspace_data is None
        assert window.start_screen.create_button.isEnabled()
    finally:
        window.close()


def test_gui_create_repository_with_unicode_and_spaces(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    target = tmp_path / "проект с пробелами"
    target.mkdir()
    patch_folder_dialog(monkeypatch, target)
    window = MainWindow(build_controller(), app_settings)

    try:
        window.start_screen.create_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        data = window.workspace_page.workspace_data
        assert data is not None
        assert data.repository.path.samefile(target)
        assert data.repository.name == "проект с пробелами"
        assert data.repository.is_unborn
        assert (target / ".git").is_dir()
    finally:
        window.close()


def test_gui_create_repository_with_missing_folder_after_confirmation(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    target = tmp_path / "новый" / "проект"
    patch_folder_dialog(monkeypatch, target)
    confirmations: list[str] = []

    def confirm(box: QMessageBox) -> int:
        confirmations.append(box.text())
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    window = MainWindow(build_controller(), app_settings)

    try:
        window.start_screen.create_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        data = window.workspace_page.workspace_data
        assert data is not None
        assert data.repository.path.samefile(target)
        assert data.repository.is_unborn
        assert target.is_dir()
        assert (target / ".git").is_dir()
        assert confirmations and str(target) in confirmations[0]
    finally:
        window.close()


def test_gui_create_repository_with_file_path_shows_error(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    file = tmp_path / "файл.txt"
    file.write_text("данные", encoding="utf-8")
    patch_folder_dialog(monkeypatch, file)
    window = MainWindow(build_controller(), app_settings)
    shown: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(
        window,
        "_show_error",
        lambda title, error, **kwargs: shown.append((title, error)),
    )

    try:
        window.start_screen.create_button.click()
        wait_until(qt_app, lambda: bool(shown))

        title, error = shown[0]
        assert title == "Не удалось создать Git-репозиторий"
        assert isinstance(error, InitPathInvalidError)
        assert window.stack.currentWidget() is window.start_screen
        assert window.workspace_page.workspace_data is None
        assert not (tmp_path / ".git").exists()
    finally:
        window.close()


def test_gui_create_repository_inside_existing_repository_shows_error(
    qt_app, make_repo, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    root = make_repo("gui-parent", commits=1)
    target = root / "nested"
    target.mkdir()
    patch_folder_dialog(monkeypatch, target)
    window = MainWindow(build_controller(), app_settings)
    shown: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(
        window,
        "_show_error",
        lambda title, error, **kwargs: shown.append((title, error)),
    )

    try:
        window.start_screen.create_button.click()
        wait_until(qt_app, lambda: bool(shown))

        _title, error = shown[0]
        assert isinstance(error, InitAlreadyRepositoryError)
        assert error.repository_path is not None
        assert error.repository_path.samefile(root)
        assert not (target / ".git").exists()
        assert window.stack.currentWidget() is window.start_screen
    finally:
        window.close()


def test_gui_open_plain_folder_offers_create_repository_here(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    plain = tmp_path / "plain-gui"
    plain.mkdir()
    patch_folder_dialog(monkeypatch, plain)

    def click_create(box: QMessageBox) -> int:
        for button in box.buttons():
            if button.objectName() == "create_repository_here_button":
                button.click()
                break
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "exec", click_create)
    window = MainWindow(build_controller(), app_settings)

    try:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        data = window.workspace_page.workspace_data
        assert data is not None
        assert data.repository.path.samefile(plain)
        assert data.repository.is_unborn
        assert (plain / ".git").is_dir()
        assert window.stack.currentWidget() is window.workspace_page
    finally:
        window.close()
