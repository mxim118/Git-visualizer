"""GUI-тесты списка конфликтов и доступности действий в окне операции."""

from PySide6.QtWidgets import QWidget

from git_visualizer.domain.enums import ConflictType
from git_visualizer.domain.models import ChangedFile, GitOperationKind, GitOperationState
from git_visualizer.presentation.dialogs import git_operation_dialog
from git_visualizer.presentation.dialogs.git_operation_dialog import GitOperationDialog


def merge_state(files: tuple[ChangedFile, ...]) -> GitOperationState:
    return GitOperationState(
        kind=GitOperationKind.MERGE,
        conflicted_paths=tuple(file.path for file in files),
        can_abort=True,
        can_continue=not files,
    )


def test_conflict_list_scrolls_and_keeps_position_after_a_file_is_resolved(qt_app) -> None:
    parent = QWidget()
    dialog = GitOperationDialog(parent)
    files = tuple(
        ChangedFile(
            path=f"conflict-{index}.txt",
            old_path=f"old-{index}.txt",
            is_conflicted=True,
            conflict_type=ConflictType.DELETED_BY_US,
        )
        for index in range(60)
    )
    dialog.set_snapshot(merge_state(files), files)
    dialog.resize(640, 380)
    dialog.show()
    qt_app.processEvents()
    try:
        tree = dialog.conflicts_tree
        scroll = tree.verticalScrollBar()
        assert scroll.maximum() > 0
        tree.setCurrentItem(tree.topLevelItem(35))
        scroll.setValue(30)
        current = tree.currentItem().text(0)
        assert current == "old-35.txt → conflict-35.txt"
        assert "DU" in tree.currentItem().text(1)
        assert scroll.value() == 30

        remaining = files[1:]
        dialog.set_snapshot(merge_state(remaining), remaining)

        assert tree.currentItem().text(0) == current
        assert scroll.value() == 30
        assert tree.topLevelItemCount() == 59
    finally:
        dialog.close()


def test_mark_resolved_menu_uses_unmerged_path_and_waits_for_current_status(
    qt_app, monkeypatch
) -> None:
    parent = QWidget()
    dialog = GitOperationDialog(parent)
    files = (ChangedFile(path="new.txt", old_path="old.txt", is_conflicted=True),)
    state = merge_state(files)
    dialog.set_snapshot(state, files)
    dialog.show()
    qt_app.processEvents()
    requested: list[str] = []
    dialog.mark_resolved_requested.connect(requested.append)

    class FakeMenu:
        def __init__(self, _parent: QWidget) -> None:
            self.actions = {}

        def command(self, _text: str, *, glyph: str) -> object:
            action = object()
            self.actions[glyph] = action
            return action

        def exec(self, _position) -> object:
            return self.actions["check"]

    monkeypatch.setattr(git_operation_dialog, "ActionMenu", FakeMenu)
    tree = dialog.conflicts_tree
    position = tree.visualItemRect(tree.topLevelItem(0)).center()
    try:
        dialog._show_conflicts_menu(position)
        assert requested == ["new.txt"]

        dialog.set_loading()
        dialog._show_conflicts_menu(position)
        assert requested == ["new.txt"]
        assert not dialog.abort_operation_button.isEnabled()
        assert not dialog.refresh_button.isEnabled()
        assert tree.topLevelItemCount() == 1

        dialog.set_load_error()
        assert not dialog.mark_resolved_button.isEnabled()
        assert dialog.refresh_button.isEnabled()

        dialog.set_snapshot(state, files)
        assert dialog.mark_resolved_button.isEnabled()
        dialog.set_busy(True)
        assert not dialog.mark_resolved_button.isEnabled()
        assert not dialog.abort_operation_button.isEnabled()
    finally:
        dialog.close()
