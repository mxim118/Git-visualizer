"""GUI-integration-тесты Partial Stage/Unstage на реальном Git (ТЗ 24, 28.3)."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog

from git_visualizer.application.errors import PartialDiffStaleError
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
from git_visualizer.infrastructure.git.git_errors import GitCommandError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.windows.main_window import MainWindow

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


def wait_until(
    qt_app, predicate: Callable[[], bool], *, timeout: float = 15.0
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


def configure_identity(git: Git, path: Path) -> None:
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


def open_diff(
    qt_app, window: MainWindow, *, staged: bool, expected_hunks: int
) -> None:
    panel = window.workspace_page.changes_panel
    tree = panel.staged_tree if staged else panel.unstaged_tree
    tree.setCurrentItem(tree.topLevelItem(0))
    panel.diff_button.click()
    wait_until(
        qt_app,
        lambda: not window.diff_overlay.isHidden()
        and not window.hunk_panel.isHidden()
        and window.hunk_panel.hunk_count == expected_hunks,
    )


def commit_all(git: Git, path: Path, message: str) -> None:
    git(path, "add", "-A")
    git(
        path,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", message,
    )


def write_two_hunks_base(path: Path) -> None:
    lines = [f"line {number}" for number in range(1, 21)]
    (path / "file0.txt").write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n"
    )


def modify_two_hunks(path: Path) -> bytes:
    lines = [f"line {number}" for number in range(1, 21)]
    lines[1] = "line 2 changed"
    lines[16] = "line 17 changed"
    content = "\n".join(lines) + "\n"
    (path / "file0.txt").write_text(content, encoding="utf-8", newline="\n")
    return content.encode()


def write_three_hunks_base(path: Path) -> None:
    lines = [f"line {number}" for number in range(1, 31)]
    (path / "file0.txt").write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n"
    )


def modify_three_hunks(path: Path) -> bytes:
    lines = [f"line {number}" for number in range(1, 31)]
    lines[1] = "line 2 changed"
    lines[13] = "line 14 changed"
    lines[25] = "line 26 changed"
    content = "\n".join(lines) + "\n"
    (path / "file0.txt").write_text(content, encoding="utf-8", newline="\n")
    return content.encode()


def test_gui_stage_one_hunk_of_two_refreshes_state_and_keeps_worktree(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings,
        name="gui-partial-stage",
    )
    try:
        write_two_hunks_base(path)
        commit_all(git, path, "base")
        worktree_before = modify_two_hunks(path)
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.unstaged_files) == 1)

        open_diff(qt_app, window, staged=False, expected_hunks=2)
        hunk_panel = window.hunk_panel
        assert hunk_panel.is_supported
        assert hunk_panel.is_action_enabled is False
        assert "Выберите" in hunk_panel.status_text

        hunk_panel.combo.setCurrentIndex(0)
        assert hunk_panel.is_action_enabled is True
        hunk_panel.action_button.click()

        wait_until(
            qt_app,
            lambda: "Hunk 1 добавлен в индекс" in hunk_panel.status_text,
        )
        assert (path / "file0.txt").read_bytes() == worktree_before
        staged = git(path, "diff", "--cached", "--", "file0.txt")
        unstaged = git(path, "diff", "--", "file0.txt")
        assert "+line 2 changed" in staged
        assert "+line 17 changed" not in staged
        assert "+line 17 changed" in unstaged
        # Панель остаётся в исходной unstaged-секции: выбранный hunk исчез,
        # оставшийся hunk виден сразу, без закрытия и повторного открытия diff.
        assert "Unstaged diff" in window.diff_overlay.diff_view.base_label.text()
        assert hunk_panel.hunk_count == 1
        assert "+line 17 changed" in window.diff_overlay.diff_view.text
        assert "Hunk 1 добавлен" in window.statusBar().currentMessage()

        # Повторный Stage из той же обновлённой панели: оставшийся hunk уходит
        # в index, рабочий файл по-прежнему не меняется.
        hunk_panel.combo.setCurrentIndex(0)
        assert hunk_panel.is_action_enabled is True
        hunk_panel.action_button.click()
        wait_until(
            qt_app,
            lambda: git(path, "diff", "--", "file0.txt") == "",
        )
        assert (path / "file0.txt").read_bytes() == worktree_before
        assert "+line 2 changed" in git(path, "diff", "--cached", "--", "file0.txt")
        assert "+line 17 changed" in git(path, "diff", "--cached", "--", "file0.txt")
        # В текущей секции изменений не осталось — показывается staged diff.
        wait_until(
            qt_app,
            lambda: "Staged diff" in window.diff_overlay.diff_view.base_label.text()
            and hunk_panel.hunk_count == 2,
        )
    finally:
        window.close()


def test_gui_stage_last_of_three_hunks_keeps_remaining_hunks_visible(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings,
        name="gui-partial-stage-third",
    )
    try:
        write_three_hunks_base(path)
        commit_all(git, path, "base")
        worktree_before = modify_three_hunks(path)
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.unstaged_files) == 1)

        open_diff(qt_app, window, staged=False, expected_hunks=3)
        hunk_panel = window.hunk_panel

        # Пользователь ставит в index третий (последний) hunk.
        hunk_panel.combo.setCurrentIndex(2)
        hunk_panel.action_button.click()

        wait_until(
            qt_app,
            lambda: "Hunk 3 добавлен в индекс" in hunk_panel.status_text,
        )
        assert (path / "file0.txt").read_bytes() == worktree_before
        staged = git(path, "diff", "--cached", "--", "file0.txt")
        unstaged = git(path, "diff", "--", "file0.txt")
        assert "+line 26 changed" in staged
        assert "+line 2 changed" not in staged
        assert "+line 14 changed" not in staged
        assert "+line 2 changed" in unstaged
        assert "+line 14 changed" in unstaged
        assert "+line 26 changed" not in unstaged

        # Панель не должна показывать уже staged hunk как будто он остался:
        # в исходной unstaged-секции видны ровно два оставшихся hunks.
        assert "Unstaged diff" in window.diff_overlay.diff_view.base_label.text()
        assert hunk_panel.is_supported
        assert hunk_panel.hunk_count == 2
        assert "+line 2 changed" in window.diff_overlay.diff_view.text
        assert "+line 14 changed" in window.diff_overlay.diff_view.text
        assert "+line 26 changed" not in window.diff_overlay.diff_view.text
        assert hunk_panel.selected_hunk_index is None
        assert hunk_panel.is_action_enabled is False
    finally:
        window.close()


def test_gui_unstage_one_hunk_keeps_worktree_and_remaining_staged(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings,
        name="gui-partial-unstage",
    )
    try:
        write_two_hunks_base(path)
        commit_all(git, path, "base")
        worktree_before = modify_two_hunks(path)
        git(path, "add", "--", "file0.txt")
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.staged_files) == 1)

        open_diff(qt_app, window, staged=True, expected_hunks=2)
        hunk_panel = window.hunk_panel
        assert hunk_panel.action_text == "Unstage hunk"

        hunk_panel.combo.setCurrentIndex(1)
        hunk_panel.action_button.click()

        wait_until(
            qt_app,
            lambda: "Hunk 2 убран из индекса" in hunk_panel.status_text,
        )
        assert (path / "file0.txt").read_bytes() == worktree_before
        staged = git(path, "diff", "--cached", "--", "file0.txt")
        unstaged = git(path, "diff", "--", "file0.txt")
        assert "+line 2 changed" in staged
        assert "+line 17 changed" not in staged
        assert "+line 17 changed" in unstaged
        # Панель остаётся в staged-секции: оставшийся staged hunk виден сразу.
        assert "Staged diff" in window.diff_overlay.diff_view.base_label.text()
        assert hunk_panel.hunk_count == 1
        assert hunk_panel.action_text == "Unstage hunk"

        # Unstage последнего staged hunk: секция становится пустой, панель
        # переключается на оставшийся unstaged diff.
        hunk_panel.combo.setCurrentIndex(0)
        hunk_panel.action_button.click()
        wait_until(
            qt_app,
            lambda: git(path, "diff", "--cached", "--", "file0.txt") == ""
            and "Unstaged diff"
            in window.diff_overlay.diff_view.base_label.text(),
        )
        assert (path / "file0.txt").read_bytes() == worktree_before
        assert "Unstaged diff" in window.diff_overlay.diff_view.base_label.text()
        assert hunk_panel.action_text == "Stage hunk"
        assert "+line 2 changed" in window.diff_overlay.diff_view.text
        assert "+line 17 changed" in window.diff_overlay.diff_view.text
    finally:
        window.close()


def test_gui_binary_file_disables_hunk_selection_with_reason(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings,
        name="gui-partial-binary",
    )
    try:
        binary = path / "image.bin"
        binary.write_bytes(b"\x00\x01\x02")
        commit_all(git, path, "binary base")
        binary.write_bytes(b"\x00\x09\x02")
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.unstaged_files) == 1)

        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        panel.diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and not window.hunk_panel.isHidden(),
        )

        hunk_panel = window.hunk_panel
        assert hunk_panel.is_supported is False
        assert hunk_panel.is_action_enabled is False
        assert "бинарный файл" in hunk_panel.status_text
        assert window.diff_overlay.diff_view.message_text
    finally:
        window.close()


def test_gui_stale_diff_reloads_and_shows_error_state(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings,
        name="gui-partial-stale",
    )
    try:
        write_two_hunks_base(path)
        commit_all(git, path, "base")
        modify_two_hunks(path)
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.unstaged_files) == 1)
        open_diff(qt_app, window, staged=False, expected_hunks=2)
        errors: list[tuple[str, BaseException]] = []
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, error, **kwargs: errors.append((title, error)),
        )
        hunk_panel = window.hunk_panel
        hunk_panel.combo.setCurrentIndex(0)

        # Файл изменился после того, как diff был показан.
        (path / "file0.txt").write_text(
            "unrelated edit\n", encoding="utf-8", newline="\n"
        )
        hunk_panel.action_button.click()

        wait_until(qt_app, lambda: bool(errors))
        assert isinstance(errors[0][1], PartialDiffStaleError)
        assert git(path, "diff", "--cached", "--name-only") == ""
        wait_until(
            qt_app,
            lambda: "успели измениться" in hunk_panel.status_text
            and "+unrelated edit" in window.diff_overlay.diff_view.text,
        )
        # Diff перечитан: панель снова показывает актуальный hunk и остаётся
        # выключенной до осознанного повторного выбора.
        assert hunk_panel.is_supported
        assert hunk_panel.is_action_enabled is False
    finally:
        window.close()


def test_gui_unborn_partial_unstage_disabled_but_full_unstage_works(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings,
        name="gui-partial-unborn", commits=0,
    )
    try:
        file = path / "первый файл.txt"
        file.write_text("content\n", encoding="utf-8")
        git(path, "add", "--", file.name)
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.staged_files) == 1)

        panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(0))
        panel.diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and not window.hunk_panel.isHidden(),
        )
        hunk_panel = window.hunk_panel
        assert hunk_panel.is_supported is False
        assert "нет HEAD" in hunk_panel.status_text
        assert panel.unstage_button.isEnabled()

        panel.unstage_button.click()

        wait_until(qt_app, lambda: len(panel.unstaged_files) == 1)
        assert panel.staged_files == ()
        assert file.read_text(encoding="utf-8") == "content\n"
        assert panel.unstaged_files[0].is_untracked
    finally:
        window.close()


def test_gui_conflicted_file_disables_partial_actions(
    qt_app, make_repo, git, monkeypatch, app_settings
) -> None:
    path, window = open_window(
        qt_app, make_repo, git, monkeypatch, app_settings,
        name="gui-partial-conflict", commits=0,
    )
    try:
        file = path / "conflict.txt"
        file.write_text("base\n", encoding="utf-8")
        commit_all(git, path, "base")
        git(path, "switch", "-q", "-c", "feature")
        file.write_text("feature\n", encoding="utf-8")
        commit_all(git, path, "feature")
        git(path, "switch", "-q", "main")
        file.write_text("main\n", encoding="utf-8")
        commit_all(git, path, "main")
        with pytest.raises(GitCommandError):
            git(path, "merge", "feature")
        panel = window.workspace_page.changes_panel
        panel.refresh_button.click()
        wait_until(qt_app, lambda: len(panel.unstaged_files) == 1)

        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        panel.diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and not window.hunk_panel.isHidden(),
        )

        hunk_panel = window.hunk_panel
        assert hunk_panel.is_supported is False
        assert hunk_panel.is_action_enabled is False
        assert "конфликт" in hunk_panel.status_text
        assert "<<<<<<<" in file.read_text(encoding="utf-8")
    finally:
        window.close()
