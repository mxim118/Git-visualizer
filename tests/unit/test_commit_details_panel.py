"""Unit-тесты панели деталей коммита: контекстное меню списка файлов (FR-HIST-10)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import FileChange
from git_visualizer.presentation.widgets.commit_details_panel import CommitDetailsPanel


def make_panel() -> CommitDetailsPanel:
    panel = CommitDetailsPanel()
    panel.resize(500, 400)
    panel.show()
    panel.set_files(
        (
            FileChange(path="first.txt", change_type=FileChangeType.MODIFIED),
            FileChange(path="second.txt", change_type=FileChangeType.ADDED),
        )
    )
    panel.files_tree.setCurrentItem(panel.files_tree.topLevelItem(0))
    return panel


def test_files_menu_offers_diff_and_history_only_for_a_file(qt_app) -> None:
    panel = make_panel()
    try:
        for text in ("Diff", "История файла"):
            action = next(
                action
                for action in panel.build_files_menu(None).actions()
                if action.text() == text
            )
            assert action.isEnabled() is False

        change = FileChange(path="second.txt", change_type=FileChangeType.ADDED)
        diff_action = next(
            action
            for action in panel.build_files_menu(change).actions()
            if action.text() == "Diff"
        )
        history_action = next(
            action
            for action in panel.build_files_menu(change).actions()
            if action.text() == "История файла"
        )
        assert diff_action.isEnabled() is True
        assert history_action.isEnabled() is True

        selected: list[FileChange] = []
        history_requests: list[FileChange] = []
        panel.file_selected.connect(selected.append)
        panel.file_history_requested.connect(history_requests.append)

        history_action.trigger()
        assert history_requests == [change]
        assert selected == []

        diff_action.trigger()
        assert selected == [change], "«Diff» открывает diff тем же сигналом"
        assert panel.selected_file == change
        assert panel.files_tree.currentItem() is panel.files_tree.topLevelItem(1)
    finally:
        panel.close()


def test_right_click_opens_menu_for_the_row_under_cursor_without_opening_diff(
    qt_app, monkeypatch
) -> None:
    """ПКМ не выбирает файл для diff, а меню не меняет прежнюю текущую строку."""
    panel = make_panel()
    try:
        first = panel.files_tree.topLevelItem(0)
        second = panel.files_tree.topLevelItem(1)
        selected: list[str] = []
        panel.file_selected.connect(lambda change: selected.append(change.path))
        panel.files_tree.setCurrentItem(first)
        selected.clear()

        opened: list[str | None] = []

        def fake_menu(self, file_change):
            opened.append(None if file_change is None else file_change.path)
            return QMenu(self)

        monkeypatch.setattr(CommitDetailsPanel, "build_files_menu", fake_menu)
        monkeypatch.setattr(QMenu, "exec", lambda self, *args, **kwargs: None)

        # Настоящий правый клик: QTreeWidget делает строку под курсором текущей,
        # но diff по этому событию открываться не должен.
        QTest.mouseClick(
            panel.files_tree.viewport(),
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
            panel.files_tree.visualItemRect(second).center(),
        )
        qt_app.processEvents()

        assert selected == []
        assert panel.selected_file is not None
        assert panel.selected_file.path == "first.txt"

        # Событие контекстного меню: меню строится для строки под курсором, а
        # после закрытия текущая строка (и выбор файла) возвращаются прежними.
        panel._show_files_menu(panel.files_tree.visualItemRect(second).center())
        qt_app.processEvents()

        assert opened == ["second.txt"], "действие относится к строке под курсором"
        assert selected == [], "меню не открывает diff"
        assert panel.files_tree.currentItem() is first
        assert panel.selected_file is not None
        assert panel.selected_file.path == "first.txt"

        # Обычный левый клик по-прежнему открывает diff выбранного файла.
        QTest.mouseClick(
            panel.files_tree.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            panel.files_tree.visualItemRect(second).center(),
        )
        qt_app.processEvents()

        assert selected == ["second.txt"]
        assert panel.selected_file is not None
        assert panel.selected_file.path == "second.txt"
    finally:
        panel.close()
