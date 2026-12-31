"""Нижняя панель Changes: раздельные списки Staged/Unstaged и действия с индексом.

Виджет не запускает Git: ``ChangedFile`` передаёт Presentation после фоновой
загрузки через Application Services, а нажатия кнопок только испускают сигналы —
решение и сам Git-вызов остаются в Application Layer. Один файл может быть в обоих
списках (``MM``/``AM``): выбор строки сообщает не только файл, но и секцию — от неё
зависит, какой diff запрашивать и какое действие доступно. Клик по файлу только
выбирает его; diff открывается отдельной кнопкой ``Diff``, поэтому выбранный файл
можно сначала добавить в индекс или убрать из него. DiffOverlay размещается в
широкой правой области Changes; те же действия и проверки остаются в контроллере.

Кнопки ``Stage``/``Unstage`` действуют на выделенные файлы (их может быть
несколько), ``Stage All``/``Unstage All`` — на всю секцию. Выделение в списке
множественное: Shift+щелчок и Shift+стрелка добавляют диапазон, Ctrl+щелчок —
отдельные файлы; выделение в другой секции при этом снимается. ``Diff`` доступен,
только когда выделен ровно один файл. Presentation перед массовой операцией
показывает её область действия (``scope_summary``/``scope_details``).

``Discard Changes`` — необратимая отмена незакоммиченных изменений выделенных
файлов (``discard_requested``). У отслеживаемого файла отменяются и индексное, и
рабочее изменение, поэтому кнопка одна для обеих секций: она стоит в заголовке
слева от ``Diff``/``Commit``. Подтверждение с предупреждением строит MainWindow по
текстам ``discard_confirmation``; у неотслеживаемого файла оно другое — удаляется
сам файл.

Stash — вкладка внутри этой же панели (решение 58), а не отдельная основная
панель: ``StashPanel`` показывает список записей, создание, Apply/Pop/Drop и
передаёт запрос показа содержимого в существующий ``DiffOverlay``. Сигналы
вкладки пересылаются наружу как ``stash_*``; ``stash_tab_activated`` сообщает,
что список пора загрузить (лениво, при первом открытии вкладки).
"""

from __future__ import annotations
from git_visualizer.localization import tr, translated_static

from git_visualizer.presentation.theme import colors, toned_style
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel

from collections.abc import Sequence
from dataclasses import dataclass

from git_visualizer.presentation.widgets.action_menu import ActionMenu, command_icon
from PySide6.QtCore import QSize, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel, QPlainTextEdit, QToolButton,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import ChangedFile, GitOperationState, StashEntry
from git_visualizer.presentation.operation_texts import operation_blocks_writes
from git_visualizer.presentation.widgets.stash_panel import StashPanel

_CHANGE_LABELS: dict[FileChangeType, str] = {
    FileChangeType.ADDED: "добавлен",
    FileChangeType.MODIFIED: "изменён",
    FileChangeType.DELETED: "удалён",
    FileChangeType.RENAMED: "переименован",
    FileChangeType.COPIED: "скопирован",
    FileChangeType.TYPE_CHANGED: "тип изменён",
}

# Порядок категорий в описании массовой операции фиксирован: так текст не зависит
# от порядка файлов в выводе Git.
_SCOPE_CATEGORY_ORDER: tuple[tuple[FileChangeType, str], ...] = (
    (FileChangeType.ADDED, "добавленные"),
    (FileChangeType.MODIFIED, "изменённые"),
    (FileChangeType.DELETED, "удалённые"),
    (FileChangeType.RENAMED, "переименованные"),
    (FileChangeType.COPIED, "скопированные"),
    (FileChangeType.TYPE_CHANGED, "со сменой типа"),
)
_UNTRACKED_CATEGORY = "не отслеживаются"

# Цвет статуса — вспомогательный признак: секции уже разделены заголовками и списком.

_NOT_LOADED_TEXT = "Изменения не загружены"
_LOADING_TEXT = "Загрузка изменений…"
_CLEAN_TEXT = "Изменений нет — рабочая директория чиста."
_STAGED_HINT = "В индексе (staged)"
_UNSTAGED_HINT = "Ещё не в индексе (unstaged)"

_DISCARD_TEXT = "Discard Changes"
_DISCARD_TOOLTIP = (
    "Отменить все незакоммиченные изменения выбранных файлов (индекс и рабочая "
    "директория). Действие необратимо и требует подтверждения. У неотслеживаемых "
    "файлов удаляются сами файлы. Конфликтующие файлы не затрагиваются."
)

_OPERATION_BLOCKED_HINT = (
    "Пока Git-операция не завершена, изменять индекс, файлы и refs нельзя. "
    "Доступны Diff, обновление статуса и действия с конфликтами."
)


class _FileSection(QWidget):
    """Plain section heading instead of a native framed group box."""

    def __init__(self, title):
        super().__init__()
        self.heading = QLabel(title, self)
        self.heading.setProperty("typographyRole", "heading")
        self.heading.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.conflicts_label = QLabel(self)
        self.conflicts_label.setObjectName("changes_conflicts_count")
        self.conflicts_label.hide()
        self.setTitle(title)

    def title(self):
        return self.heading.text()

    def setTitle(self, title):  # match existing group API
        self.heading.setText(title)
        self.setAccessibleName(title)

    def set_conflicts(self, count):
        self.conflicts_label.setText(tr('Конфликты: {0}', count) if count else "")
        self.conflicts_label.setVisible(bool(count))


class ChangesPanel(QWidget):
    """Изменения рабочей директории: списки Unstaged/Staged, обновление и действия.

    Сигнал ``file_selected(ChangedFile, staged)`` сообщает текущий файл выбора
    вместе с секцией; ``refresh_requested()`` — просьбу обновить состояние;
    ``diff_requested(ChangedFile, staged)`` — открыть diff выбранного файла;
    ``stage_requested(tuple[ChangedFile, ...])``/``unstage_requested(...)`` —
    действия с выделенными файлами; ``stage_all_requested()``/
    ``unstage_all_requested()`` — массовые действия; ``discard_requested(...)`` —
    отменить все незакоммиченные изменения выделенных файлов; ``commit_requested()``
    — открыть окно сообщения коммита.
    Черновик хранится рядом со списками файлов. Кнопка доступна только при
    наличии изменений в индексе; операции Git выполняет контроллер.
    """

    file_selected = Signal(object, bool)  # ChangedFile, staged
    refresh_requested = Signal()
    diff_requested = Signal(object, bool)  # ChangedFile, staged
    stage_requested = Signal(object)  # tuple[ChangedFile, ...]
    unstage_requested = Signal(object)  # tuple[ChangedFile, ...]
    stage_all_requested = Signal()
    unstage_all_requested = Signal()
    discard_requested = Signal(object)  # tuple[ChangedFile, ...]
    commit_requested = Signal()  # открыть окно сообщения коммита
    operation_dialog_requested = Signal()
    operation_write_blocked = Signal()
    stash_refresh_requested = Signal()
    stash_create_requested = Signal(str)  # сообщение
    stash_show_requested = Signal(object)  # StashEntry
    stash_apply_requested = Signal(object)  # StashEntry
    stash_pop_requested = Signal(object)  # StashEntry
    stash_drop_requested = Signal(object)  # StashEntry
    stash_selection_changed = Signal()
    stash_tab_activated = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("changes_panel")

        self._restoring_file = False
        self._changes: tuple[ChangedFile, ...] = ()
        self._unstaged_files: tuple[ChangedFile, ...] = ()
        self._staged_files: tuple[ChangedFile, ...] = ()
        # Текущий файл выбора (для diff) и все выделенные файлы (для действий).
        self._selected_file: ChangedFile | None = None
        self._selected_files: tuple[ChangedFile, ...] = ()
        self._selected_is_staged = False
        self._loaded = False
        self._busy = False
        self._show_routine_status = False
        self._status_important = False
        # Состояние незавершённой операции приходит из Application. Любое
        # состояние (включая UNSUPPORTED/UNKNOWN) блокирует действия записи.
        self._operation_state: GitOperationState | None = None
        self._conflicted_files: tuple[ChangedFile, ...] = ()

        self.status_label = ShimmerLabel(tr(_NOT_LOADED_TEXT))
        self.status_label.setObjectName("changes_status")
        toned_style(self.status_label, "color: #64748b;")
        self.status_label.setWordWrap(True)

        self.refresh_button = QPushButton(tr('Обновить'), self)
        self.refresh_button.setObjectName("changes_refresh_button")
        self.refresh_button.setToolTip(tr('Запросить состояние рабочей директории заново'))
        self.refresh_button.clicked.connect(self.refresh_requested)

        self.diff_button = QPushButton("Diff", self)
        self.diff_button.setObjectName("changes_diff_button")
        self.diff_button.setToolTip(
            tr('Открыть diff выбранного файла (клик по файлу только выбирает его; при выделении нескольких файлов Diff недоступен)')
        )
        self.diff_button.clicked.connect(self._request_diff_selected)

        self.discard_button = QPushButton(_DISCARD_TEXT, self)
        self.discard_button.setObjectName("changes_discard_button")
        self.discard_button.setToolTip(tr(_DISCARD_TOOLTIP))
        self.discard_button.clicked.connect(self._write_request(self._request_discard_selected))

        self.message_edit = QPlainTextEdit(self)
        self.message_edit.setObjectName("changes_commit_message")
        self.message_edit.setPlaceholderText(tr('Сообщение коммита'))
        self.message_edit.setAccessibleName(tr('Сообщение коммита'))
        self.message_edit.setMaximumHeight(78)
        self.commit_button = QPushButton(tr('Создать коммит'), self)
        self.commit_button.setProperty("primary", True)
        self.commit_button.setObjectName("changes_commit_button")
        self.commit_button.clicked.connect(self._write_request(self._request_commit))

        self.operation_button = QPushButton(tr('Операция Git…'), self)
        self.operation_button.setObjectName("changes_operation_button")
        self.operation_button.clicked.connect(self.operation_dialog_requested)
        self.operation_button.hide()

        overflow = self.more_actions = QToolButton(self)
        overflow.setObjectName("changes_more_actions")
        overflow.setIcon(command_icon("more"))
        overflow.setIconSize(QSize(19, 19))
        overflow.setFixedSize(34, 30)
        overflow.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        overflow.setToolTip(tr('Другие действия с изменениями'))
        overflow.setAccessibleName(tr('Другие действия с изменениями'))
        overflow.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = ActionMenu(overflow)
        listed = (self.diff_button, self.discard_button, self.refresh_button)
        items = [menu.command(label, button.click, glyph=glyph, danger=(button is self.discard_button))
                 for button, label, glyph in zip(listed, (tr('Открыть diff'), tr('Отменить изменения…'), tr('Обновить список')),
                                                ("diff", "trash", "refresh"))]
        def sync_menu():
            for button, action in zip(listed, items):
                action.setEnabled(button.isEnabled())
        menu.aboutToShow.connect(sync_menu)
        overflow.setMenu(menu)
        for button in listed:
            button.hide()

        (
            self.unstaged_group,
            self.unstaged_tree,
            self.stage_button,
            self.stage_all_button,
        ) = self._make_section(
            "Unstaged",
            "unstaged_changes_group",
            tr(_UNSTAGED_HINT),
            primary_text="Stage",
            primary_object_name="changes_stage_button",
            primary_tooltip=(
                tr('Добавить выделенные файлы в индекс (конфликты пропускаются)')
            ),
            primary_slot=self._request_stage_selected,
            bulk_text="Stage All",
            bulk_object_name="changes_stage_all_button",
            bulk_tooltip=tr('Добавить в индекс все изменения (конфликты пропускаются)'),
            bulk_slot=self._request_stage_all,
        )
        (
            self.staged_group,
            self.staged_tree,
            self.unstage_button,
            self.unstage_all_button,
        ) = self._make_section(
            "Staged",
            "staged_changes_group",
            tr(_STAGED_HINT),
            primary_text="Unstage",
            primary_object_name="changes_unstage_button",
            primary_tooltip=(
                tr('Убрать выделенные файлы из индекса, сохранив изменения рабочей директории')
            ),
            primary_slot=self._request_unstage_selected,
            bulk_text="Unstage All",
            bulk_object_name="changes_unstage_all_button",
            bulk_tooltip=(
                tr('Убрать из индекса все файлы, сохранив изменения рабочей директории')
            ),
            bulk_slot=self._request_unstage_all,
        )

        self.unstaged_tree.itemSelectionChanged.connect(
            self._on_unstaged_selection_changed
        )
        self.staged_tree.itemSelectionChanged.connect(
            self._on_staged_selection_changed
        )

        self.splitter = QSplitter(Qt.Orientation.Vertical, self)
        self.splitter.setObjectName("changes_splitter")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(7)
        self.splitter.addWidget(self.unstaged_group)
        self.splitter.addWidget(self.staged_group)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([1, 1])

        self.changes_page = QWidget(self)
        self.changes_page.setObjectName("changes_files_page")
        changes_layout = QVBoxLayout(self.changes_page)
        changes_layout.setContentsMargins(0, 0, 0, 0)
        changes_layout.setSpacing(6)
        left = QWidget(self.changes_page)
        left.setMinimumWidth(250)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0,2,5,0)
        left_layout.setSpacing(7)
        left_layout.addWidget(self.status_label)
        left_layout.addWidget(self.splitter,1)
        left_layout.addStretch(0)
        label = QLabel(tr('Сообщение коммита'), left)
        label.setBuddy(self.message_edit)
        left_layout.addWidget(label)
        left_layout.addWidget(self.message_edit)
        left_layout.addWidget(self.commit_button)
        self.preview = QWidget(self.changes_page)
        self.preview.setObjectName("changes_preview")
        self.preview.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        right_layout = QVBoxLayout(self.preview)
        right_layout.setContentsMargins(0,0,0,0)
        self.preview_hint = QLabel(tr('Выберите файл, чтобы увидеть изменения.'), self.preview)
        self.preview_hint.setWordWrap(True)
        toned_style(self.preview_hint, "color: #64748b;")
        self.preview_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right_layout.addWidget(self.preview_hint)
        self.columns = QSplitter(Qt.Orientation.Horizontal,self.changes_page)
        self.columns.setChildrenCollapsible(False)
        self.columns.setHandleWidth(7)
        self.columns.addWidget(left)
        self.columns.addWidget(self.preview)
        self.columns.setStretchFactor(0,0)
        self.columns.setStretchFactor(1,1)
        self.columns.setSizes([280,760])
        changes_layout.addWidget(self.columns,1)

        self.stash_panel = StashPanel(self)
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("changes_tabs")
        self.tabs.tabBar().setDrawBase(False)
        corner = QWidget(self.tabs)
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 0, 0, 0)
        corner_layout.setSpacing(5)
        corner_layout.addWidget(self.operation_button)
        corner_layout.addWidget(self.more_actions)
        self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
        self.operation_button.hide()
        self.tabs.addTab(self.changes_page, tr('Файлы'))
        self._stash_tab_index = self.tabs.addTab(self.stash_panel, "Stash")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self.stash_panel.refresh_requested.connect(self.stash_refresh_requested)
        self.stash_panel.create_requested.connect(self.stash_create_requested)
        self.stash_panel.show_requested.connect(self.stash_show_requested)
        self.stash_panel.apply_requested.connect(self.stash_apply_requested)
        self.stash_panel.pop_requested.connect(self.stash_pop_requested)
        self.stash_panel.drop_requested.connect(self.stash_drop_requested)
        self.stash_panel.selection_changed.connect(self.stash_selection_changed)
        self.stash_panel.operation_write_blocked.connect(self.operation_write_blocked)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(self.tabs, 1)

        self.clear()

    def set_routine_visible(self, visible: bool) -> None:
        self._show_routine_status = bool(visible)
        self._sync_status_visibility()

    def _sync_status_visibility(self) -> None:
        self.status_label.setVisible(self._show_routine_status or self._status_important or self._busy)

    def refresh_appearance(self) -> None:
        self.more_actions.setIcon(command_icon("more"))
        icon = command_icon("file")
        for tree, files, staged in ((self.unstaged_tree, self._unstaged_files, False),
                                    (self.staged_tree, self._staged_files, True)):
            for index, change in enumerate(files):
                item = tree.topLevelItem(index)
                if item is not None:
                    item.setIcon(0, icon)
                    item.setForeground(1, QBrush(QColor(_status_color(change, staged=staged))))
            if not files and tree.topLevelItemCount():
                tree.topLevelItem(0).setForeground(0, QBrush(QColor(colors()["muted"])))

    # --- публичный интерфейс ---

    def set_loading(self) -> None:
        """Состояние загрузки: списки заменяются сообщением, действия недоступны."""
        self._reset_files()
        self._loaded = False
        self._busy = False
        self._replace_tree(self.unstaged_tree, (), staged=False, text=tr(_LOADING_TEXT))
        self._replace_tree(self.staged_tree, (), staged=True, text=tr(_LOADING_TEXT))
        self._update_group_titles(loaded=False)
        self._update_action_buttons()
        self._status_important = True
        toned_style(self.status_label, "color: #64748b;")
        self.status_label.start_loading(tr(_LOADING_TEXT),tr('Читаем изменения'),tr('Ждём ответ Git'))
        self._sync_status_visibility()
        self.refresh_button.setEnabled(False)

    def set_changes(self, changes: Sequence[ChangedFile], *, preserve_selection: bool = False) -> None:
        """Заполняет списки; при отсутствии изменений показывает пустое состояние."""
        prior = (self._selected_file, self._selected_files, self._selected_is_staged)
        self._changes = tuple(changes)
        self._unstaged_files = tuple(
            change for change in self._changes if _belongs_to_unstaged(change)
        )
        self._staged_files = tuple(
            change for change in self._changes if change.is_staged
        )
        self._conflicted_files = tuple(
            change for change in self._changes if change.is_conflicted
        )
        self._selected_file = None
        self._selected_files = ()
        self._selected_is_staged = False
        self._loaded = True
        self._busy = False

        self._replace_tree(
            self.unstaged_tree,
            self._unstaged_files,
            staged=False,
            text=tr('Нет незакоммиченных изменений'),
        )
        self._replace_tree(
            self.staged_tree,
            self._staged_files,
            staged=True,
            text=tr('Нет файлов в индексе'),
        )
        if preserve_selection and prior[0] is not None:
            current, files, staged = prior
            tree = self.staged_tree if staged else self.unstaged_tree
            available = self._staged_files if staged else self._unstaged_files
            selected = {f.path for f in files}
            if any(f.path == current.path for f in available):
                with QSignalBlocker(tree):
                    for i, file in enumerate(available):
                        item = tree.topLevelItem(i)
                        if file.path == current.path:
                            tree.setCurrentItem(item)
                    for i, file in enumerate(available):
                        tree.topLevelItem(i).setSelected(file.path in selected)
                self._selected_file = next(f for f in available if f.path == current.path)
                self._selected_files = tuple(f for f in available if f.path in selected)
                self._selected_is_staged = staged
        self._update_group_titles(loaded=True)
        self._update_action_buttons()
        self._status_important = False
        toned_style(self.status_label, "color: #64748b;")
        self.status_label.setText(_summary_text(self._unstaged_files, self._staged_files))
        self._sync_status_visibility()
        self.refresh_button.setEnabled(True)

    def set_error(self, message: str) -> None:
        """Ошибка загрузки статуса: списки очищаются, причина видна в панели."""
        self._reset_files()
        self._loaded = False
        self._busy = False
        self._replace_tree(
            self.unstaged_tree, (), staged=False, text=tr('Не удалось загрузить')
        )
        self._replace_tree(
            self.staged_tree, (), staged=True, text=tr('Не удалось загрузить')
        )
        self._update_group_titles(loaded=False)
        self._update_action_buttons()
        self._status_important = True
        toned_style(self.status_label, "color: #b91c1c;")
        self.status_label.setText(message)
        self._sync_status_visibility()
        self.refresh_button.setEnabled(True)

    def set_busy(self, busy: bool) -> None:
        """Блокирует действия, пока Application выполняет операцию с индексом."""
        self._busy = busy
        if busy and self._loaded and self._operation_state is None and (
                self.status_label.text()==_summary_text(self._unstaged_files,self._staged_files)):
            self.status_label.start_loading(self.status_label.text(),tr('Выполняем операцию'),tr('Ожидаем завершения'))
        elif not busy and self._loaded:
            self.status_label.stop_loading()
        self._sync_status_visibility()
        self._update_action_buttons()

    def set_operation_state(self, state: GitOperationState | None) -> None:
        """Обновляет кнопку окна операции и блокировку действий записи."""
        self._operation_state = state
        if state is not None:
            self.status_label.stop_loading()
            count = len(state.conflicted_paths)
            self.operation_button.setText(
                tr('Поиск (Bisect)…') if state.bisect else tr('Конфликты ({0})…', count) if count else tr('Операция Git…')
            )
        self.operation_button.setVisible(state is not None)
        self.stash_panel.set_operation_blocked(state is not None)
        self._update_action_buttons()

    @property
    def operation_state(self) -> GitOperationState | None:
        return self._operation_state

    @property
    def conflicted_files(self) -> tuple[ChangedFile, ...]:
        return self._conflicted_files

    @property
    def writes_blocked(self) -> bool:
        """Действия записи блокируются любой обнаруженной операцией."""
        return operation_blocks_writes(self._operation_state)

    def select_file(self, path: str, *, staged: bool) -> bool:
        """Выбирает файл в указанной секции (обновление diff после операции).

        :return: ``True``, если файл найден в секции и выбран; ``False`` — файла
            там уже нет (например, после unstage изменений не осталось).
        """
        files = self._staged_files if staged else self._unstaged_files
        tree = self.staged_tree if staged else self.unstaged_tree
        for index, change in enumerate(files):
            if change.path == path:
                self._restoring_file = True
                try:
                    tree.clearSelection()
                    tree.setCurrentItem(tree.topLevelItem(index))
                finally:
                    self._restoring_file = False
                return True
        return False

    def clear_selection(self) -> None:
        """Снимает выбор в обоих списках (закрытие панели diff)."""
        self._selected_file = None
        self._selected_files = ()
        self._selected_is_staged = False
        for tree in (self.unstaged_tree, self.staged_tree):
            self._clear_selection(tree)
        self._update_action_buttons()

    def clear(self) -> None:
        """Сбрасывает панель (репозиторий закрыт или ещё не загружен)."""
        self._reset_files()
        self._loaded = False
        self._busy = False
        self.set_operation_state(None)
        self._replace_tree(
            self.unstaged_tree, (), staged=False, text=tr(_NOT_LOADED_TEXT)
        )
        self._replace_tree(self.staged_tree, (), staged=True, text=tr(_NOT_LOADED_TEXT))
        self._update_group_titles(loaded=False)
        self._update_action_buttons()
        self._status_important = False
        toned_style(self.status_label, "color: #64748b;")
        self.status_label.setText(tr(_NOT_LOADED_TEXT))
        self._sync_status_visibility()
        self.refresh_button.setEnabled(True)
        self.stash_panel.clear()
        self._update_stash_tab_title()

    # --- Stash: вкладка внутри этой панели ---

    @property
    def is_stash_tab_active(self) -> bool:
        """Открыта ли вкладка Stash (список загружается лениво при активации)."""
        return self.tabs.currentIndex() == self._stash_tab_index

    def show_changes_tab(self) -> None:
        """Переключает на список изменений (например, чтобы показать конфликт)."""
        self.tabs.setCurrentIndex(0)

    def set_stash_context(
        self,
        *,
        has_head: bool,
        has_changes: bool,
        has_unmerged: bool,
    ) -> None:
        """Передаёт вкладке доступность Create/Apply/Pop."""
        self.stash_panel.set_context(
            has_head=has_head,
            has_changes=has_changes,
            has_unmerged=has_unmerged,
        )

    def set_stash_loading(self) -> None:
        """Показывает, что список Stash читается из Git."""
        self.stash_panel.set_loading()
        self._update_stash_tab_title()

    def set_stash_entries(self, entries: Sequence[StashEntry]) -> None:
        """Заполняет список Stash; выбор сохраняется по commit hash."""
        self.stash_panel.set_entries(entries)
        self._update_stash_tab_title()

    def set_stash_error(self, message: str) -> None:
        """Показывает ошибку чтения списка Stash."""
        self.stash_panel.set_error(message)
        self._update_stash_tab_title()

    def set_stash_busy(self, busy: bool) -> None:
        """Блокирует действия вкладки Stash на время операции."""
        self.stash_panel.set_busy(busy)

    def set_stash_status(self, message: str) -> None:
        """Показывает итог операции Stash после перечитывания списка."""
        self.stash_panel.set_status(message)

    def clear_stash_message(self) -> None:
        """Очищает поле сообщения после успешного создания Stash."""
        self.stash_panel.clear_message()

    @property
    def stash_entries(self) -> tuple[StashEntry, ...]:
        return self.stash_panel.entries

    @property
    def selected_stash_entry(self) -> StashEntry | None:
        return self.stash_panel.selected_entry

    def _on_tab_changed(self, index: int) -> None:
        self.more_actions.setVisible(index == 0)
        if index == self._stash_tab_index:
            self.stash_tab_activated.emit()

    def _update_stash_tab_title(self) -> None:
        title = "Stash"
        entries = self.stash_panel.entries
        if self.stash_panel.is_loaded and entries:
            title = f"Stash ({len(entries)})"
        self.tabs.setTabText(self._stash_tab_index, title)

    @property
    def changes(self) -> tuple[ChangedFile, ...]:
        return self._changes

    @property
    def unstaged_files(self) -> tuple[ChangedFile, ...]:
        return self._unstaged_files

    @property
    def staged_files(self) -> tuple[ChangedFile, ...]:
        return self._staged_files

    @property
    def selected_file(self) -> ChangedFile | None:
        """Текущий файл списка, если он входит в выделение (иначе первый выделенный)."""
        return self._selected_file

    @property
    def selected_files(self) -> tuple[ChangedFile, ...]:
        """Все выделенные файлы активной секции в порядке списка."""
        return self._selected_files

    @property
    def selected_is_staged(self) -> bool:
        return self._selected_is_staged

    @property
    def is_busy(self) -> bool:
        return self._busy

    @property
    def is_clean(self) -> bool:
        """Изменения загружены, и их нет."""
        return (
            not self._changes
            and self.status_label.text() == tr(_CLEAN_TEXT)
        )

    # --- внутренняя реализация ---

    def _reset_files(self) -> None:
        self._changes = ()
        self._unstaged_files = ()
        self._staged_files = ()
        self._conflicted_files = ()
        self._selected_file = None
        self._selected_files = ()
        self._selected_is_staged = False

    def _make_section(
        self,
        title: str,
        object_name: str,
        hint_text: str,
        *,
        primary_text: str,
        primary_object_name: str,
        primary_tooltip: str,
        primary_slot,
        bulk_text: str,
        bulk_object_name: str,
        bulk_tooltip: str,
        bulk_slot,
    ) -> tuple[_FileSection, QTreeWidget, QPushButton, QPushButton]:
        group = _FileSection(title)
        group.setObjectName(object_name)

        hint = QLabel(hint_text)
        hint.setObjectName(f"{object_name}_hint")
        toned_style(hint, "color: #94a3b8;")

        tree = QTreeWidget()
        tree.setObjectName(f"{object_name}_tree")
        tree.setHeaderLabels([tr('Файл'), tr('Статус')])
        tree.setRootIsDecorated(False)
        tree.setUniformRowHeights(True)
        tree.setMinimumHeight(28)
        tree.setAlternatingRowColors(False)
        tree.setProperty("quietList", True)
        tree.setMouseTracking(True)
        tree.setIconSize(QSize(15, 15))
        tree.setIndentation(0)
        tree.setHeaderHidden(True)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)

        primary = self._make_action_button(
            primary_text, primary_object_name, primary_tooltip, primary_slot
        )
        bulk = self._make_action_button(
            bulk_text, bulk_object_name, bulk_tooltip, bulk_slot
        )
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addWidget(primary)
        actions.addWidget(bulk)
        actions.addStretch(1)

        layout = QVBoxLayout(group)
        layout.setContentsMargins(2, 5, 2, 5)
        layout.setSpacing(6)
        heading = QHBoxLayout()
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(6)
        heading.addWidget(group.heading)
        heading.addStretch(1)
        heading.addWidget(group.conflicts_label)
        layout.addLayout(heading)
        group.setToolTip(hint.text())
        hint.setParent(group)
        hint.hide()
        layout.addWidget(tree, 1)
        layout.addLayout(actions)
        return group, tree, primary, bulk

    def _make_action_button(
        self, text: str, object_name: str, tooltip: str, slot
    ) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(object_name)
        button.setToolTip(tooltip)
        button.clicked.connect(self._write_request(slot))
        return button

    def _replace_tree(
        self,
        tree: QTreeWidget,
        files: Sequence[ChangedFile],
        *,
        staged: bool,
        text: str,
    ) -> None:
        tree.blockSignals(True)
        tree.clear()
        if not files:
            item = QTreeWidgetItem([text, ""])
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            tree.addTopLevelItem(item)
            item.setFirstColumnSpanned(True)
            item.setForeground(0, QBrush(QColor(colors()["muted"])))
            item.setToolTip(0, text)
        else:
            icon = command_icon("file")
            for index, change in enumerate(files):
                item = QTreeWidgetItem(
                    [_display_path(change), _change_label(change, staged=staged)]
                )
                item.setIcon(0, icon)
                item.setToolTip(0, _display_path(change))
                item.setToolTip(1, _status_hint(change, staged=staged))
                item.setForeground(
                    1, QBrush(QColor(_status_color(change, staged=staged)))
                )
                item.setData(0, Qt.ItemDataRole.UserRole, index)
                tree.addTopLevelItem(item)
        tree.blockSignals(False)

    def _fit_file_sections(self) -> None:
        """Keep short lists adjacent at the top; only long lists consume spare height."""
        heights = []
        for group, tree in ((self.unstaged_group, self.unstaged_tree),
                            (self.staged_group, self.staged_tree)):
            # Use logical font metrics, not the current viewport size. If there are
            # many rows the splitter can still shrink either scrollable section.
            step = max(28, tree.sizeHintForRow(0) + 2, tree.fontMetrics().height() + 12)
            tree_height = max(30, tree.topLevelItemCount() * step + 5)
            tree.setMaximumHeight(tree_height)
            group.layout().invalidate()
            # The title and action row have fixed sizes; reserve their space.
            fixed = max(60, max(group.heading.sizeHint().height(), group.conflicts_label.sizeHint().height())
                        + max(self.stage_button.sizeHint().height(), self.unstage_button.sizeHint().height())
                        + 22)
            limit = tree_height + fixed
            group.setMaximumHeight(limit)
            heights.append(limit)
        self.splitter.setMaximumHeight(sum(heights) + self.splitter.handleWidth())
        self.splitter.setSizes(heights)

    def _update_group_titles(self, *, loaded: bool) -> None:
        if loaded:
            self.unstaged_group.setTitle(tr('Вне индекса ({0})', len(self._unstaged_files)))
            self.staged_group.setTitle(tr('В индексе ({0})', len(self._staged_files)))
            self.unstaged_group.set_conflicts(len(self._conflicted_files))
        else:
            self.unstaged_group.setTitle(tr('Вне индекса'))
            self.staged_group.setTitle(tr('В индексе'))
            self.unstaged_group.set_conflicts(0)
        self._fit_file_sections()

    def _update_action_buttons(self) -> None:
        """Доступность действий: выбрана подходящая секция и нет операции."""
        available = self._loaded and not self._busy
        # При конфликте нажатие показывает причину блокировки, обычный
        # обработчик записи при этом не вызывается.
        blocked = available and self.writes_blocked
        selected_files = self._selected_files
        selected = self._selected_file
        single_selection = len(selected_files) == 1 and selected is not None
        self.diff_button.setEnabled(available and single_selection)
        self.stage_button.setEnabled(
            blocked or (
                available and not self._selected_is_staged
                and any(change.can_stage for change in selected_files)
            )
        )
        self.unstage_button.setEnabled(
            blocked or (
                available and self._selected_is_staged
                and any(change.is_staged for change in selected_files)
            )
        )
        self.stage_all_button.setEnabled(
            blocked or (available and any(change.can_stage for change in self._changes))
        )
        self.unstage_all_button.setEnabled(
            blocked or (available and any(change.is_staged for change in self._changes))
        )
        self.discard_button.setEnabled(
            blocked or (available and any(change.can_discard for change in selected_files))
        )
        self.commit_button.setEnabled(
            blocked or (available and any(change.is_staged for change in self._changes))
        )
        self.commit_button.setToolTip(self._commit_tooltip())

    def _write_request(self, request):
        def guarded():
            if self.writes_blocked:
                self.operation_write_blocked.emit()
                return
            request()

        return guarded

    def _commit_tooltip(self) -> str:
        """Понятная причина, почему кнопка Commit недоступна."""
        if not self._loaded:
            return tr('Коммит недоступен: изменения не загружены.')
        if self._busy:
            return tr('Выполняется операция с индексом…')
        if operation_blocks_writes(self._operation_state):
            return tr(_OPERATION_BLOCKED_HINT)
        if not any(change.is_staged for change in self._changes):
            return tr('Нет staged-изменений: добавьте файлы в индекс.')
        return tr('Создать коммит только из изменений в индексе.')

    def _request_commit(self) -> None:
        if not self.commit_button.isEnabled():
            return
        self.commit_requested.emit()

    def _on_unstaged_selection_changed(self) -> None:
        self._sync_selection(
            self.unstaged_tree, files=self._unstaged_files, staged=False
        )

    def _on_staged_selection_changed(self) -> None:
        self._sync_selection(
            self.staged_tree, files=self._staged_files, staged=True
        )

    def _sync_selection(
        self,
        tree: QTreeWidget,
        *,
        files: Sequence[ChangedFile],
        staged: bool,
    ) -> None:
        """Собирает выделенные файлы и текущий файл из списка.

        В режиме ``ExtendedSelection`` Qt сам обрабатывает Shift+стрелку и
        Shift+щелчок. Активной считается та секция, в которой есть выделение:
        выбор в другой секции снимается. ``file_selected`` сообщает текущий файл
        (последний в диапазоне) — по нему открывается diff и обновляется панель;
        операции получают весь ``selected_files``.
        """
        selected_indexes: list[int] = []
        for item in tree.selectedItems():
            index = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(index, int) and 0 <= index < len(files):
                selected_indexes.append(index)
        selected_indexes.sort()

        if not selected_indexes:
            self._selected_file = None
            self._selected_files = ()
            self._selected_is_staged = staged
            self._update_action_buttons()
            return

        other_tree = self.staged_tree if not staged else self.unstaged_tree
        self._clear_selection(other_tree)

        current = tree.currentItem()
        current_index = (
            current.data(0, Qt.ItemDataRole.UserRole)
            if current is not None
            else None
        )
        chosen_index = (
            current_index
            if current_index in selected_indexes
            else selected_indexes[0]
        )
        self._selected_files = tuple(files[index] for index in selected_indexes)
        self._selected_file = files[chosen_index]
        self._selected_is_staged = staged
        self._update_action_buttons()
        self.file_selected.emit(self._selected_file, staged)

    def _request_diff_selected(self) -> None:
        selected = self._selected_file
        if (
            selected is None
            or len(self._selected_files) != 1
            or not self._loaded
            or self._busy
        ):
            return
        self.diff_requested.emit(selected, self._selected_is_staged)

    def _request_stage_selected(self) -> None:
        files = tuple(
            change for change in self._selected_files if change.can_stage
        )
        if (
            not files
            or self._selected_is_staged
            or not self._loaded
            or self._busy
        ):
            return
        self.stage_requested.emit(files)

    def _request_unstage_selected(self) -> None:
        files = tuple(
            change for change in self._selected_files if change.is_staged
        )
        if (
            not files
            or not self._selected_is_staged
            or not self._loaded
            or self._busy
        ):
            return
        self.unstage_requested.emit(files)

    def _request_stage_all(self) -> None:
        if self._loaded and not self._busy:
            self.stage_all_requested.emit()

    def _request_unstage_all(self) -> None:
        if self._loaded and not self._busy:
            self.unstage_all_requested.emit()

    def _request_discard_selected(self) -> None:
        """Запрашивает отмену изменений выделенных файлов (подтверждает MainWindow)."""
        files = tuple(
            change for change in self._selected_files if change.can_discard
        )
        if not files or not self._loaded or self._busy:
            return
        self.discard_requested.emit(files)

    @staticmethod
    def _clear_selection(tree: QTreeWidget) -> None:
        tree.blockSignals(True)
        tree.clearSelection()
        tree.setCurrentItem(None)
        tree.blockSignals(False)


def _belongs_to_unstaged(change: ChangedFile) -> bool:
    """Секция Unstaged: рабочее изменение, неотслеживаемый файл или конфликт."""
    return change.is_unstaged or change.is_untracked or change.is_conflicted


def _summary_text(
    unstaged: Sequence[ChangedFile], staged: Sequence[ChangedFile]
) -> str:
    if not unstaged and not staged:
        return tr(_CLEAN_TEXT)
    return tr('Вне индекса: {0} · В индексе: {1}', len(unstaged), len(staged))


def _display_path(change: ChangedFile) -> str:
    if change.old_path:
        return f"{change.old_path} → {change.path}"
    return change.path


def _change_label(change: ChangedFile, *, staged: bool) -> str:
    if change.is_conflicted:
        return tr('конфликт')
    if change.is_untracked:
        return tr('не отслеживается (папка)') if change.path.endswith("/") else tr('не отслеживается')
    change_type = change.staged_change if staged else change.unstaged_change
    if change_type is None:
        return ""
    return tr(_CHANGE_LABELS.get(change_type, change_type.value))


def _status_hint(change: ChangedFile, *, staged: bool) -> str:
    if change.is_conflicted:
        return tr('Файл не согласован (unmerged): разрешите конфликт в Git')
    if change.is_untracked:
        return tr('Git не отслеживает этот файл')
    if staged:
        return tr('Изменение добавлено в индекс')
    return tr('Изменение ещё не добавлено в индекс')


def _status_color(change: ChangedFile, *, staged: bool) -> str:
    c = colors()
    if change.is_conflicted:
        return c["danger"]
    if change.is_untracked:
        return c["muted"]
    return c["add_text"] if staged else c["warning"]


# --- описание области действия массовой операции (для подтверждения в UI) ---


def scope_summary(files: Sequence[ChangedFile], *, staged: bool) -> str:
    """Категории файлов массовой операции: сколько каких изменений будет затронуто.

    ``staged=True`` — файлы уже в индексе и будут из него убраны (Unstage All);
    ``staged=False`` — файлы будут добавлены в индекс (Stage All). Неотслеживаемые
    файлы отдельной категорией. Порядок категорий фиксирован.
    """
    counts: dict[str, int] = {}
    for change in files:
        category = _scope_category(change, staged=staged)
        if category is not None:
            counts[category] = counts.get(category, 0) + 1

    lines = [tr('Всего файлов: {0}', len(files))]
    for _change_type, label in translated_static(_SCOPE_CATEGORY_ORDER):
        if counts.get(label):
            lines.append(f"• {label}: {counts[label]}")
    if counts.get(tr(_UNTRACKED_CATEGORY)):
        lines.append(f"• {tr(_UNTRACKED_CATEGORY)}: {counts[tr(_UNTRACKED_CATEGORY)]}")
    return "\n".join(lines)


def scope_details(files: Sequence[ChangedFile], *, staged: bool) -> str:
    """Построчный список файлов массовой операции для раздела «Подробнее»."""
    return "\n".join(
        f"{_change_label(change, staged=staged)}: {_display_path(change)}"
        for change in files
    )


def _scope_category(change: ChangedFile, *, staged: bool) -> str | None:
    if not staged and change.is_untracked:
        return tr(_UNTRACKED_CATEGORY)
    change_type = change.staged_change if staged else change.unstaged_change
    if change_type is None:
        return None
    return dict(translated_static(_SCOPE_CATEGORY_ORDER)).get(change_type, change_type.value)


# --- подтверждение необратимой отмены изменений ---


@dataclass(frozen=True, kw_only=True)
class DiscardConfirmation:
    """Тексты диалога Discard Changes; сам диалог показывает MainWindow."""

    title: str
    question: str
    warning: str
    details: str


def discard_confirmation(
    change: ChangedFile | Sequence[ChangedFile], *, has_head: bool
) -> DiscardConfirmation:
    """Подтверждение отмены изменений одного или нескольких файлов.

    Принимает как один ``ChangedFile`` (прежний вызов), так и последовательность
    выделенных файлов. У отслеживаемого файла отменяются все незакоммиченные
    изменения (индекс и рабочая директория), поэтому предупреждение обязательно
    говорит о необратимости. ``has_head=False`` — в репозитории ещё нет коммитов:
    отменить рабочее изменение к ``HEAD`` нельзя, файл только убирается из индекса
    и остаётся неотслеживаемым. Staged-добавленного файла нет в ``HEAD``: при
    отмене он удаляется из индекса и рабочей директории. У неотслеживаемого файла
    подтверждение отдельное — удаляется сам файл.
    """
    files = (change,) if isinstance(change, ChangedFile) else tuple(change)
    if not files:
        raise ValueError("Discard confirmation requires at least one file")
    if len(files) > 1:
        return _many_discard_confirmation(files, has_head=has_head)

    change = files[0]
    if change.is_untracked:
        is_directory = change.path.endswith("/")
        display_path = change.path.removesuffix("/")
        what = tr('каталог') if is_directory else tr('файл')
        removed = (
            tr('Каталог и всё его содержимое будут удалены с диска безвозвратно.')
            if is_directory
            else tr('Файл будет удалён с диска безвозвратно.')
        )
        return DiscardConfirmation(
            title=tr('Discard Changes — удаление'),
            question=tr('Удалить неотслеживаемый {0} «{1}»?', what, display_path),
            warning=(
                tr('Операция необратима: Git не отслеживает этот {0}, поэтому восстановить его из коммита невозможно. {1} Убедитесь, что данные больше не нужны.', what, removed)
            ),
            details=tr('Путь: {0}', change.path),
        )

    warning_lines = [
        tr('Операция необратима: приложение не сможет восстановить отменённые изменения.')
    ]
    if not has_head:
        warning_lines.append(
            tr('В репозитории ещё нет коммитов: файл будет убран из индекса и останется в рабочей директории как неотслеживаемый.')
        )
    elif change.staged_change is FileChangeType.ADDED:
        warning_lines.append(
            tr('Файла нет в последнем коммите: он будет удалён из индекса и рабочей директории.')
        )
    else:
        warning_lines.append(
            tr('Все незакоммиченные изменения (в индексе и рабочей директории) будут отменены: файл вернётся к состоянию последнего коммита (HEAD).')
        )
    details_lines = [tr('Текущий путь: {0}', change.path)]
    if change.old_path:
        details_lines.append(tr('Прежний путь: {0}', change.old_path))
    details_lines.append(
        tr('Git: git restore --source=HEAD --staged --worktree -- <путь>') if has_head
        else tr('Git: git rm --cached --force -q -- <путь> (файл остаётся на диске)')
    )
    return DiscardConfirmation(
        title="Discard Changes",
        question=tr('Отменить все незакоммиченные изменения файла «{0}»?', _display_path(change)),
        warning="\n\n".join(warning_lines),
        details="\n".join(details_lines),
    )


def _many_discard_confirmation(
    changes: Sequence[ChangedFile], *, has_head: bool
) -> DiscardConfirmation:
    """Подтверждение отмены изменений сразу нескольких выделенных файлов.

    Одно предупреждение охватывает весь набор: общая необратимость, отдельно
    отслеживаемые (восстанавливаются к ``HEAD``) и неотслеживаемые (удаляются с
    диска). Полный список путей и действие по каждому файлу — в «Подробнее».
    """
    tracked = tuple(change for change in changes if not change.is_untracked)
    untracked = tuple(change for change in changes if change.is_untracked)
    warning_lines = [
        tr('Операция необратима: приложение не сможет восстановить отменённые изменения.')
    ]
    if tracked and not has_head:
        warning_lines.append(
            tr('В репозитории ещё нет коммитов: отслеживаемые файлы будут убраны из индекса и останутся в рабочей директории как неотслеживаемые.')
        )
    if tracked and has_head:
        warning_lines.append(
            tr('Отслеживаемые файлы ({0}): все незакоммиченные изменения (в индексе и рабочей директории) будут отменены, файлы вернутся к состоянию последнего коммита (HEAD). Файлов, которых нет в HEAD, это тоже касается: они будут удалены.', len(tracked))
        )
    if untracked:
        warning_lines.append(
            tr('Неотслеживаемые файлы и каталоги ({0}): будут удалены с диска безвозвратно — восстановить их из коммита невозможно.', len(untracked))
        )

    details_lines = [tr('Всего файлов: {0}', len(changes))]
    for change in changes:
        if change.is_untracked:
            action = tr('неотслеживаемый: файл будет удалён с диска')
        else:
            action = (
                tr('изменения будут отменены (git restore --source=HEAD --staged --worktree -- путь)')
                if has_head else tr('будет убран только из индекса; файл останется на диске (git rm --cached --force -q -- путь)')
            )
        details_lines.append(f"• {_display_path(change)} — {action}")

    return DiscardConfirmation(
        title=(
            f"Discard Changes — {len(changes)} "
            f"{_files_word(len(changes))}"
        ),
        question=(
            tr('Отменить все незакоммиченные изменения выбранных файлов ({0})?', len(changes))
        ),
        warning="\n\n".join(warning_lines),
        details="\n".join(details_lines),
    )


def _files_word(count: int) -> str:
    """Русская форма слова «файл» для заголовка подтверждения."""
    if count % 10 == 1 and count % 100 != 11:
        return tr('файл')
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return tr('файла')
    return tr('файлов')
