"""Вкладка Stash нижней панели Changes.

Виджет не запускает Git: список, доступность действий и содержимое передаёт
Presentation после фоновых задач Application. Вкладка показывает selector, hash,
сообщение и дату записи; содержимое открывается существующим ``DiffOverlay``.
Кнопка создания выключена с видимой причиной, если HEAD unborn, в репозитории
есть unmerged-файлы или сохранять нечего. Apply и Pop дополнительно требуют
чистого рабочего дерева и индекса. Drop подтверждает MainWindow.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel

from collections.abc import Sequence

from git_visualizer.presentation.typography import mono_font
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.models import StashEntry
from git_visualizer.presentation.stash_texts import (
    format_stash_date,
    stash_availability_hint,
    stash_restore_unavailable_reason,
)

_EMPTY_TEXT = "Сохранённых изменений нет"
_NOT_LOADED_TEXT = "Stash не загружен"
_LOADING_TEXT = "Загрузка Stash…"
_FAILED_TEXT = "Не удалось загрузить"
_BUSY_TEXT = "Выполняется Stash…"

_CREATE_TOOLTIP = (
    "Сохранить tracked (staged и unstaged) и untracked изменения в новый Stash. "
    "Ignored-файлы не включаются."
)
_REFRESH_TOOLTIP = "Перечитать список Stash из Git"
_SHOW_TOOLTIP = "Показать содержимое выбранной записи поверх окна"
_SHOW_UNAVAILABLE = "Выберите запись Stash."
_OPERATION_BLOCKED_HINT = (
    "Пока Git-операция не завершена, действия Stash заблокированы."
)
_DROP_TOOLTIP = "Удалить выбранную запись Stash (с подтверждением)"
_APPLY_TOOLTIP = (
    "Применить Stash с восстановлением индекса (--index). Запись останется в списке."
)
_POP_TOOLTIP = (
    "Применить Stash с восстановлением индекса и удалить запись только при успехе."
)


class StashPanel(QWidget):
    """Вкладка Stash: список записей, создание и действия с выбранной записью.

    Сигналы: ``create_requested(str)`` — сохранить изменения с сообщением;
    ``refresh_requested()`` — перечитать список; ``show_requested(StashEntry)`` —
    открыть содержимое; ``apply_requested``/``pop_requested``/``drop_requested`` —
    действия с выбранной записью; ``selection_changed()`` — выбранная запись
    сменилась или сброшена.
    """

    create_requested = Signal(str)
    refresh_requested = Signal()
    show_requested = Signal(object)  # StashEntry
    apply_requested = Signal(object)  # StashEntry
    pop_requested = Signal(object)  # StashEntry
    drop_requested = Signal(object)  # StashEntry
    selection_changed = Signal()
    operation_write_blocked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("stash_panel")

        self._entries: tuple[StashEntry, ...] = ()
        self._selected: StashEntry | None = None
        # Hash, который нужно снова выбрать после перечитывания списка: загрузка
        # очищает строки, но выбор пользователя не должен теряться без причины.
        self._restore_hash: str | None = None
        self._busy = False
        self._loading = False
        self._loaded = False
        self._has_head = False
        self._has_changes = False
        self._has_unmerged = False
        self._operation_blocked = False

        self.message_edit = QLineEdit(self)
        self.message_edit.setObjectName("stash_message_edit")
        self.message_edit.setPlaceholderText(tr('Сообщение Stash (обязательно)'))
        self.message_edit.setToolTip(
            tr('Сообщение обязательно: одна непустая строка без переводов строк.')
        )
        self.message_edit.textChanged.connect(self._update_actions)

        self.create_button = QPushButton(tr('Сохранить в Stash'), self)
        self.create_button.setObjectName("stash_create_button")
        self.create_button.setProperty("primary", True)
        self.create_button.setToolTip(tr(_CREATE_TOOLTIP))
        self.create_button.clicked.connect(self._write_request(self._request_create))

        self.refresh_button = QPushButton(tr('Обновить'), self)
        self.refresh_button.setObjectName("stash_refresh_button")
        self.refresh_button.setToolTip(tr(_REFRESH_TOOLTIP))
        self.refresh_button.clicked.connect(self._request_refresh)

        create_row = QHBoxLayout()
        create_row.setContentsMargins(0, 0, 0, 0)
        create_row.setSpacing(6)
        create_row.addWidget(self.message_edit, 1)
        create_row.addWidget(self.create_button)
        create_row.addWidget(self.refresh_button)

        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("stash_hint")
        toned_style(self.hint_label, "color: #64748b;")
        self.hint_label.setWordWrap(True)

        self.tree = QTreeWidget(self)
        self.tree.setObjectName("stash_tree")
        self.tree.setHeaderLabels(["Stash", tr('Сообщение'), tr('Дата'), "Hash"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setProperty("quietList", True)
        self.tree.setMouseTracking(True)
        self.tree.setIndentation(0)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.currentItemChanged.connect(self._on_current_item_changed)

        self.show_button = QPushButton(tr('Показать'), self)
        self.show_button.setObjectName("stash_show_button")
        self.show_button.setToolTip(tr(_SHOW_TOOLTIP))
        self.show_button.clicked.connect(self._request_show)

        self.apply_button = QPushButton("Apply", self)
        self.apply_button.setObjectName("stash_apply_button")
        self.apply_button.setToolTip(tr(_APPLY_TOOLTIP))
        self.apply_button.clicked.connect(self._write_request(self._request_apply))

        self.pop_button = QPushButton("Pop", self)
        self.pop_button.setObjectName("stash_pop_button")
        self.pop_button.setToolTip(tr(_POP_TOOLTIP))
        self.pop_button.clicked.connect(self._write_request(self._request_pop))

        self.drop_button = QPushButton("Drop", self)
        self.drop_button.setObjectName("stash_drop_button")
        self.drop_button.setToolTip(tr(_DROP_TOOLTIP))
        self.drop_button.clicked.connect(self._write_request(self._request_drop))

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addWidget(self.show_button)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.pop_button)
        actions.addWidget(self.drop_button)
        actions.addStretch(1)

        self.status_label = ShimmerLabel(self)
        self.status_label.setObjectName("stash_status")
        toned_style(self.status_label, "color: #64748b;")
        self.status_label.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)
        layout.addLayout(create_row)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.tree, 1)
        layout.addLayout(actions)
        layout.addWidget(self.status_label)

        self.clear()

    # --- публичный интерфейс ---

    @property
    def entries(self) -> tuple[StashEntry, ...]:
        return self._entries

    @property
    def selected_entry(self) -> StashEntry | None:
        return self._selected

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def is_loading(self) -> bool:
        return self._loading

    @property
    def is_busy(self) -> bool:
        return self._busy

    def set_context(
        self,
        *,
        has_head: bool,
        has_changes: bool,
        has_unmerged: bool,
    ) -> None:
        """Доступность Create/Apply/Pop по состоянию репозитория и Changes."""
        self._has_head = has_head
        self._has_changes = has_changes
        self._has_unmerged = has_unmerged
        hint = stash_availability_hint(
            has_head=has_head,
            has_changes=has_changes,
            has_unmerged=has_unmerged,
        )
        self.hint_label.setText(hint)
        self.hint_label.setVisible(bool(hint))
        self._update_actions()

    def set_loading(self) -> None:
        """Идёт чтение списка Stash: список заменяется сообщением."""
        self._restore_hash = (
            self._selected.commit_hash if self._selected is not None else None
        )
        self._entries = ()
        self._selected = None
        self._loaded = False
        self._loading = True
        self._replace_tree(text=tr(_LOADING_TEXT))
        self.status_label.start_loading(tr(_LOADING_TEXT),tr('Читаем записи Stash'),tr('Ждём ответ Git'))
        self._update_actions()

    def set_entries(self, entries: Sequence[StashEntry]) -> None:
        """Заполняет список, сохраняя выбор по устойчивому commit hash."""
        selected_hash = (
            self._selected.commit_hash
            if self._selected is not None
            else self._restore_hash
        )
        self._restore_hash = None
        self._entries = tuple(entries)
        self._loaded = True
        self._loading = False
        self.status_label.stop_loading()
        self._selected = None
        self._replace_tree(entries=self._entries)
        if selected_hash is not None:
            for index, entry in enumerate(self._entries):
                if entry.commit_hash == selected_hash:
                    self.tree.setCurrentItem(self.tree.topLevelItem(index))
                    break
        if self._selected is None:
            self.status_label.setText("")
        self._update_actions()

    def set_error(self, message: str) -> None:
        """Список не загрузился: показывается причина, действия недоступны."""
        self._entries = ()
        self._selected = None
        self._restore_hash = None
        self._loaded = False
        self._loading = False
        self._replace_tree(text=tr(_FAILED_TEXT))
        self.status_label.setText(message)
        self._update_actions()

    def set_busy(self, busy: bool) -> None:
        """Блокирует действия, пока Application выполняет операцию со Stash."""
        self._busy = busy
        if busy:
            self.status_label.start_loading(tr(_BUSY_TEXT),tr('Выполняем операцию Stash'),tr('Ждём ответ Git'))
        elif self.status_label.text() == tr(_BUSY_TEXT):
            self.status_label.setText("")
        self._update_actions()

    def set_operation_blocked(self, blocked: bool) -> None:
        """Блокирует действия Stash, пока Git-операция не завершена.

        Отдельный признак нужен, потому что ``busy`` описывает конкретную
        выполняющуюся задачу, а операция может быть активной без задачи.
        Просмотр содержимого и обновление списка остаются read-only и доступны.
        """
        self._operation_blocked = blocked
        self._update_actions()

    def set_status(self, message: str) -> None:
        """Показывает итог операции (после перечитывания списка)."""
        self.status_label.setText(message)

    def clear_message(self) -> None:
        """Очищает поле сообщения после успешного создания Stash."""
        self.message_edit.clear()

    def clear(self) -> None:
        """Сбрасывает вкладку (репозиторий закрыт или ещё не загружен)."""
        self._entries = ()
        self._selected = None
        self._restore_hash = None
        self._busy = False
        self._loading = False
        self._loaded = False
        self._has_head = False
        self._has_changes = False
        self._has_unmerged = False
        self._operation_blocked = False
        self.message_edit.clear()
        self.hint_label.setText("")
        self.hint_label.hide()
        self._replace_tree(text=tr(_NOT_LOADED_TEXT))
        self.status_label.setText("")
        self._update_actions()

    # --- внутренняя реализация ---

    def _replace_tree(
        self,
        *,
        entries: Sequence[StashEntry] = (),
        text: str | None = None,
    ) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        if not entries:
            item = QTreeWidgetItem([tr(_EMPTY_TEXT) if text is None else text, "", "", ""])
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.tree.addTopLevelItem(item)
            item.setFirstColumnSpanned(True)
        else:
            for index, entry in enumerate(entries):
                item = QTreeWidgetItem(
                    [
                        entry.selector,
                        entry.message,
                        format_stash_date(entry.created_at),
                        entry.short_hash,
                    ]
                )
                item.setToolTip(1, entry.message)
                item.setFont(3, mono_font(item.font(3)))
                item.setToolTip(3, entry.commit_hash)
                item.setData(0, Qt.ItemDataRole.UserRole, index)
                self.tree.addTopLevelItem(item)
        self.tree.blockSignals(False)

    def _on_current_item_changed(
        self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None
    ) -> None:
        index = None if current is None else current.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(index, int) or not 0 <= index < len(self._entries):
            self._selected = None
        else:
            self._selected = self._entries[index]
        self._update_actions()
        self.selection_changed.emit()

    def _update_actions(self) -> None:
        idle = not self._busy and not self._loading
        blocked = idle and self._operation_blocked
        selected = self._selected

        self.message_edit.setEnabled(not self._busy and not self._operation_blocked)
        create_reason = stash_availability_hint(
            has_head=self._has_head,
            has_changes=self._has_changes,
            has_unmerged=self._has_unmerged,
        )
        if self._operation_blocked:
            create_reason = tr(_OPERATION_BLOCKED_HINT)
        if not create_reason and not self.message_edit.text().strip():
            create_reason = tr('Введите сообщение Stash (одна строка).')
        self.create_button.setEnabled(blocked or (idle and not create_reason))
        self.create_button.setToolTip(create_reason or tr(_CREATE_TOOLTIP))

        show_reason = "" if selected is not None else tr(_SHOW_UNAVAILABLE)
        self.show_button.setEnabled(
            not self._busy and not self._loading and selected is not None
        )
        self.show_button.setToolTip(show_reason or tr(_SHOW_TOOLTIP))

        restore_reason = stash_restore_unavailable_reason(
            has_head=self._has_head,
            has_changes=self._has_changes,
            has_unmerged=self._has_unmerged,
            has_selection=selected is not None,
        )
        if self._operation_blocked:
            restore_reason = tr(_OPERATION_BLOCKED_HINT)
        can_restore = idle and selected is not None and not restore_reason
        self.apply_button.setEnabled(blocked or can_restore)
        self.pop_button.setEnabled(blocked or can_restore)
        self.apply_button.setToolTip(restore_reason or tr(_APPLY_TOOLTIP))
        self.pop_button.setToolTip(restore_reason or tr(_POP_TOOLTIP))

        self.drop_button.setEnabled(blocked or (idle and selected is not None))
        self.drop_button.setToolTip(
            (tr(_OPERATION_BLOCKED_HINT) if self._operation_blocked else None)
            or (tr(_DROP_TOOLTIP) if selected is not None else tr(_SHOW_UNAVAILABLE))
        )
        self.refresh_button.setEnabled(not self._busy and not self._loading)

    def _write_request(self, request):
        def guarded():
            if self._operation_blocked:
                self.operation_write_blocked.emit()
                return
            request()

        return guarded

    def _request_create(self) -> None:
        message = self.message_edit.text().strip()
        if not self.create_button.isEnabled() or not message:
            return
        self.create_requested.emit(message)

    def _request_refresh(self) -> None:
        if not self.refresh_button.isEnabled():
            return
        self.refresh_requested.emit()

    def _request_show(self) -> None:
        if self.show_button.isEnabled() and self._selected is not None:
            self.show_requested.emit(self._selected)

    def _request_apply(self) -> None:
        if self.apply_button.isEnabled() and self._selected is not None:
            self.apply_requested.emit(self._selected)

    def _request_pop(self) -> None:
        if self.pop_button.isEnabled() and self._selected is not None:
            self.pop_requested.emit(self._selected)

    def _request_drop(self) -> None:
        if self.drop_button.isEnabled() and self._selected is not None:
            self.drop_requested.emit(self._selected)
