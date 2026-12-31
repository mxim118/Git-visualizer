"""Окно незавершённой Git-операции и конфликтующих файлов."""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style

from git_visualizer.presentation.widgets.window_style import action_row, large_dialog_layout

from collections.abc import Sequence

from git_visualizer.presentation.widgets.action_feedback import show_action_feedback

from git_visualizer.presentation.widgets.action_menu import ActionMenu
from PySide6.QtCore import QPoint, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHeaderView,
    QLabel,
    QPushButton,
    QPlainTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from git_visualizer.domain.models import ChangedFile, GitOperationKind, GitOperationState
from git_visualizer.domain.models.bisect import BisectMark
from git_visualizer.presentation.operation_texts import (
    conflict_type_text,
    bisect_evidence_text,
    operation_abort_unavailable_text,
    operation_continue_unavailable_text,
    operation_details_text,
    operation_skip_unavailable_text,
    operation_title_text,
)

_MARK_RESOLVED_TEXT = "Отметить разрешённым"


class GitOperationDialog(QDialog):
    """Показывает снимок из контроллера и передаёт запросы пользователя."""

    edit_conflict_requested = Signal(str)
    mark_resolved_requested = Signal(str)
    continue_requested = Signal()
    skip_requested = Signal()
    abort_requested = Signal()
    refresh_requested = Signal()
    bisect_mark_requested = Signal(object)
    bisect_finish_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("git_operation_dialog")
        self.setWindowTitle(tr('Операция Git и конфликты'))
        self.resize(760, 500)
        self._state: GitOperationState | None = None
        self._files: tuple[ChangedFile, ...] = ()
        self._status_available = False
        self._loading = False
        self._busy = False

        self.operation_title_label = QLabel(self)
        self.operation_title_label.setProperty("typographyRole", "heading")
        self.operation_details_label = QLabel(self)
        self.operation_title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.operation_title_label.setWordWrap(True)
        self.operation_details_label.setTextFormat(Qt.TextFormat.PlainText)
        self.operation_details_label.setWordWrap(True)
        self.operation_status_label = QLabel(self)
        self.operation_status_label.setWordWrap(True)
        self.operation_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.operation_status_label.hide()

        self.conflicts_tree = QTreeWidget(self)
        self.conflicts_tree.setHeaderLabels([tr('Файл'), tr('Конфликт')])
        self.conflicts_tree.setRootIsDecorated(False)
        self.conflicts_tree.setUniformRowHeights(True)
        self.conflicts_tree.setAlternatingRowColors(True)
        self.conflicts_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.conflicts_tree.customContextMenuRequested.connect(self._show_conflicts_menu)
        self.conflicts_tree.itemSelectionChanged.connect(self._update_actions)
        header = self.conflicts_tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)

        self.bisect_evidence = QPlainTextEdit(self)
        self.bisect_evidence.setReadOnly(True)
        self.bisect_evidence.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.bisect_evidence.hide()

        self.mark_resolved_button = QPushButton(tr(_MARK_RESOLVED_TEXT), self)
        self.mark_resolved_button.clicked.connect(self._request_mark_resolved)
        self.refresh_button = QPushButton(tr('Обновить статус'), self)
        self.refresh_button.clicked.connect(self.refresh_requested)
        self.continue_operation_button = QPushButton(tr('Продолжить'), self)
        self.continue_operation_button.clicked.connect(self.continue_requested)
        self.skip_operation_button = QPushButton(tr('Пропустить'), self)
        self.skip_operation_button.clicked.connect(self.skip_requested)
        self.abort_operation_button = QPushButton(tr('Отменить операцию'), self)
        self.abort_operation_button.clicked.connect(self.abort_requested)
        file_actions = action_row()
        self.edit_conflict_button = QPushButton(tr('Редактировать конфликт…'), self)
        self.edit_conflict_button.clicked.connect(self._request_edit)
        file_actions.addWidget(self.edit_conflict_button)
        file_actions.addWidget(self.mark_resolved_button)
        file_actions.addStretch(1)
        file_actions.addWidget(self.refresh_button)

        operation_actions = action_row()
        for button in (
            self.continue_operation_button,
            self.skip_operation_button,
            self.abort_operation_button,
        ):
            operation_actions.addWidget(button)
        self.bisect_good_button = QPushButton(tr('Работает (good)'), self)
        self.bisect_bad_button = QPushButton(tr('Не работает (bad)'), self)
        self.bisect_skip_button = QPushButton(tr('Не могу проверить (skip)'), self)
        self.bisect_finish_button = QPushButton(tr('Завершить Bisect'), self)
        for button, mark in ((self.bisect_good_button, BisectMark.GOOD),
                             (self.bisect_bad_button, BisectMark.BAD),
                             (self.bisect_skip_button, BisectMark.SKIP)):
            button.clicked.connect(lambda _checked=False, m=mark: self.bisect_mark_requested.emit(m))
            operation_actions.addWidget(button)
        self.bisect_finish_button.clicked.connect(self.bisect_finish_requested)
        operation_actions.addWidget(self.bisect_finish_button)
        operation_actions.addStretch(1)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

        layout = large_dialog_layout(self)
        layout.addWidget(self.operation_title_label)
        layout.addWidget(self.operation_details_label)
        layout.addWidget(self.conflicts_tree, 1)
        layout.addWidget(self.bisect_evidence, 1)
        layout.addLayout(file_actions)
        layout.addWidget(self.operation_status_label)
        layout.addLayout(operation_actions)
        self._update_actions()

    def reject(self) -> None:
        if not self._locked_rebase():
            super().reject()
        else:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения текущего действия Git и обновления состояния.'))

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._locked_rebase():
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения текущего действия Git и обновления состояния.'))
            event.ignore()
        else:
            super().closeEvent(event)

    def _locked_rebase(self) -> bool:
        return bool(self._busy and self._state is not None and (self._state.rebase or self._state.bisect))

    def set_snapshot(
        self, state: GitOperationState | None, files: Sequence[ChangedFile]
    ) -> None:
        previous = self._state
        self._state = state
        if self._loading and not self._busy:
            self.set_status("")
        self._loading = False
        self._status_available = state is not None
        if state is None:
            self._busy = False
            self.set_status("")
            self._set_files(())
            self.hide()
        else:
            if previous is None or previous.kind is not state.kind:
                self._busy = False
                self.set_status("")
            self.operation_title_label.setText(operation_title_text(state))
            self.operation_details_label.setText(operation_details_text(state))
            toned_style(self.operation_details_label,
                "" if state.is_supported else "color: #b91c1c; font-weight: 600;"
            )
            self._set_files(tuple(files))
        text = bisect_evidence_text(state.bisect) if state and state.bisect else ""
        if self.bisect_evidence.toPlainText() != text:
            self.bisect_evidence.setPlainText(text)
        self._update_actions()

    def set_loading(self) -> None:
        self._loading = True
        self._status_available = False
        self.set_status(tr('Загрузка состояния Git…'))
        self._update_actions()

    def set_load_error(self) -> None:
        self._loading = False
        self._status_available = False
        self.set_status(tr('Не удалось загрузить состояние Git.'), error=True)
        self._update_actions()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_actions()

    def set_status(self, message: str, *, error: bool = False) -> None:
        self.operation_status_label.setText(message)
        toned_style(self.operation_status_label,
            "color: #b91c1c;" if error else ""
        )
        self.operation_status_label.setVisible(bool(message))

    def _set_files(self, files: tuple[ChangedFile, ...]) -> None:
        if files == self._files:
            return
        self._files = files
        tree = self.conflicts_tree
        previous = tree.currentItem()
        previous_path = self._item_path(previous)
        scrollbar = tree.verticalScrollBar()
        scroll = scrollbar.value()
        with QSignalBlocker(tree):
            tree.clear()
            for change in files:
                path = (
                    f"{change.old_path} → {change.path}"
                    if change.old_path
                    else change.path
                )
                conflict = conflict_type_text(change.conflict_type)
                item = QTreeWidgetItem([path, conflict])
                item.setToolTip(0, path)
                item.setToolTip(1, conflict)
                item.setData(0, Qt.ItemDataRole.UserRole, change.path)
                tree.addTopLevelItem(item)
                if change.path == previous_path:
                    tree.setCurrentItem(item)
            tree.doItemsLayout()
            scrollbar.setValue(scroll)

    def _update_actions(self) -> None:
        state = self._state
        bisect = state.bisect if state is not None else None
        supported = state is not None and state.is_supported and bisect is None
        available = supported and self._status_available and not self._busy
        live_bisect = bisect is not None and self._status_available and not self._busy
        self.conflicts_tree.setVisible(bisect is None)
        self.bisect_evidence.setVisible(bisect is not None)
        for button in (self.bisect_good_button, self.bisect_bad_button, self.bisect_skip_button):
            button.setVisible(bisect is not None)
            button.setEnabled(bool(live_bisect and bisect.can_mark))
        self.bisect_finish_button.setVisible(bisect is not None)
        self.bisect_finish_button.setEnabled(bool(live_bisect and bisect.can_finish))
        self.refresh_button.setEnabled(
            state is not None and not self._loading and not self._busy
        )
        for button in (
            self.mark_resolved_button,
            self.continue_operation_button,
            self.abort_operation_button,
        ):
            button.setVisible(supported)
        self.skip_operation_button.setVisible(
            supported and state.kind is not GitOperationKind.MERGE
        )

        self.mark_resolved_button.setEnabled(
            available and bool(self.conflicts_tree.selectedItems())
        )
        self.edit_conflict_button.setVisible(supported)
        self.edit_conflict_button.setEnabled(self.mark_resolved_button.isEnabled())
        self.continue_operation_button.setEnabled(
            available and state is not None and state.can_continue
        )
        self.skip_operation_button.setEnabled(
            available and state is not None and state.can_skip
        )
        self.abort_operation_button.setEnabled(
            available and state is not None and state.can_abort
        )
        if state is not None and supported:
            self.continue_operation_button.setToolTip(
                tr('Продолжить операцию (без интерактивного редактора).')
                if state.can_continue else operation_continue_unavailable_text(state)
            )
            self.skip_operation_button.setToolTip(
                tr('Пропустить текущий шаг без создания пустого коммита.')
                if state.can_skip else operation_skip_unavailable_text(state)
            )
            self.abort_operation_button.setToolTip(
                tr('Отменить операцию штатной командой Git (с подтверждением).')
                if state.can_abort else operation_abort_unavailable_text(state)
            )

    @staticmethod
    def _item_path(item: QTreeWidgetItem | None) -> str | None:
        if item is None:
            return None
        return item.data(0, Qt.ItemDataRole.UserRole)

    def _request_edit(self) -> None:
        path = self._item_path(self.conflicts_tree.currentItem())
        if path and self.edit_conflict_button.isEnabled():
            self.edit_conflict_requested.emit(path)

    def _request_mark_resolved(self) -> None:
        if not self.mark_resolved_button.isEnabled():
            return
        path = self._item_path(self.conflicts_tree.selectedItems()[0])
        if path:
            self.mark_resolved_requested.emit(path)

    def _show_conflicts_menu(self, position: QPoint) -> None:
        item = self.conflicts_tree.itemAt(position)
        if item is None:
            return
        self.conflicts_tree.setCurrentItem(item)
        if not self.mark_resolved_button.isEnabled():
            return
        path = self._item_path(item)
        menu = ActionMenu(self)
        edit = menu.command(self.edit_conflict_button.text(), glyph="edit")
        mark = menu.command(tr(_MARK_RESOLVED_TEXT), glyph="check")
        chosen = menu.exec(self.conflicts_tree.viewport().mapToGlobal(position))
        if self._item_path(self.conflicts_tree.currentItem()) == path:
            if chosen is mark:
                self._request_mark_resolved()
            elif chosen is edit:
                self._request_edit()
