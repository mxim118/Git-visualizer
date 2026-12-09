"""Нижняя панель Changes: раздельные списки Staged/Unstaged и действия с индексом.

Виджет не запускает Git: ``ChangedFile`` передаёт Presentation после фоновой
загрузки через Application Services, а нажатия кнопок только испускают сигналы —
решение и сам Git-вызов остаются в Application Layer. Один файл может быть в обоих
списках (``MM``/``AM``): выбор строки сообщает не только файл, но и секцию — от неё
зависит, какой diff запрашивать и какое действие доступно. Клик по файлу только
выбирает его; diff открывается отдельной кнопкой ``Diff``, поэтому выбранный файл
можно сначала добавить в индекс или убрать из него. Сам diff показывается большой
панелью поверх окна (``DiffOverlay``), встроенного diff здесь нет.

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

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.enums import ConflictType, FileChangeType
from git_visualizer.domain.models import ChangedFile, GitOperationState, StashEntry
from git_visualizer.presentation.operation_texts import (
    conflict_type_text,
    operation_abort_unavailable_text,
    operation_blocks_writes,
    operation_continue_unavailable_text,
    operation_details_text,
    operation_kind_text,
    operation_skip_unavailable_text,
    operation_title_text,
)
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
_STAGED_COLOR = "#15803d"
_UNSTAGED_COLOR = "#b45309"
_CONFLICT_COLOR = "#b91c1c"
_UNTRACKED_COLOR = "#64748b"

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
_MARK_RESOLVED_TEXT = "Отметить разрешённым"
_CONFLICT_SECTION_HINT = (
    "Конфликтующие файлы (unmerged). Разрешите конфликт во внешнем редакторе, "
    "затем отметьте готовый файл разрешённым."
)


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
    Кнопка Commit доступна только при наличии staged-файлов; сообщение вводится в
    отдельном окне главного окна, поэтому сама панель его не хранит. Git отсюда
    не запускается.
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
    mark_resolved_requested = Signal(str)  # путь конфликтующего файла
    operation_continue_requested = Signal()
    operation_skip_requested = Signal()
    operation_abort_requested = Signal()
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

        self._changes: tuple[ChangedFile, ...] = ()
        self._unstaged_files: tuple[ChangedFile, ...] = ()
        self._staged_files: tuple[ChangedFile, ...] = ()
        # Текущий файл выбора (для diff) и все выделенные файлы (для действий).
        self._selected_file: ChangedFile | None = None
        self._selected_files: tuple[ChangedFile, ...] = ()
        self._selected_is_staged = False
        self._loaded = False
        self._busy = False
        # Состояние незавершённой операции приходит из Application. Любое
        # состояние (включая UNSUPPORTED/UNKNOWN) блокирует действия записи.
        self._operation_state: GitOperationState | None = None
        self._conflicted_files: tuple[ChangedFile, ...] = ()

        self.status_label = QLabel(_NOT_LOADED_TEXT)
        self.status_label.setObjectName("changes_status")
        self.status_label.setStyleSheet("color: #64748b;")
        self.status_label.setWordWrap(True)

        self.refresh_button = QPushButton("Обновить", self)
        self.refresh_button.setObjectName("changes_refresh_button")
        self.refresh_button.setToolTip("Запросить состояние рабочей директории заново")
        self.refresh_button.clicked.connect(self.refresh_requested)

        self.diff_button = QPushButton("Diff", self)
        self.diff_button.setObjectName("changes_diff_button")
        self.diff_button.setToolTip(
            "Открыть diff выбранного файла (клик по файлу только выбирает его; "
            "при выделении нескольких файлов Diff недоступен)"
        )
        self.diff_button.clicked.connect(self._request_diff_selected)

        self.discard_button = QPushButton(_DISCARD_TEXT, self)
        self.discard_button.setObjectName("changes_discard_button")
        self.discard_button.setToolTip(_DISCARD_TOOLTIP)
        self.discard_button.clicked.connect(self._request_discard_selected)

        self.commit_button = QPushButton("Commit", self)
        self.commit_button.setObjectName("changes_commit_button")
        self.commit_button.clicked.connect(self._request_commit)

        # Компактный блок незавершённой операции: тип/причина и Continue/Skip/
        # Abort. При отсутствии операции блок скрыт; новых панелей и splitter-ов
        # не создаётся.
        self.operation_group = QGroupBox("Операция Git", self)
        self.operation_group.setObjectName("changes_operation_group")
        self.operation_title_label = QLabel(self)
        self.operation_title_label.setObjectName("changes_operation_title")
        self.operation_title_label.setWordWrap(True)
        self.operation_details_label = QLabel(self)
        self.operation_details_label.setObjectName("changes_operation_details")
        self.operation_details_label.setWordWrap(True)
        self.operation_details_label.setStyleSheet("color: #475569;")
        self.operation_status_label = QLabel(self)
        self.operation_status_label.setObjectName("changes_operation_status")
        self.operation_status_label.setWordWrap(True)
        self.operation_status_label.hide()

        self.continue_operation_button = QPushButton("Continue", self)
        self.continue_operation_button.setObjectName(
            "changes_operation_continue_button"
        )
        self.continue_operation_button.clicked.connect(
            self._request_operation_continue
        )
        self.skip_operation_button = QPushButton("Skip", self)
        self.skip_operation_button.setObjectName("changes_operation_skip_button")
        self.skip_operation_button.clicked.connect(self._request_operation_skip)
        self.abort_operation_button = QPushButton("Abort", self)
        self.abort_operation_button.setObjectName(
            "changes_operation_abort_button"
        )
        self.abort_operation_button.clicked.connect(
            self._request_operation_abort
        )
        operation_buttons = QHBoxLayout()
        operation_buttons.setContentsMargins(0, 0, 0, 0)
        operation_buttons.setSpacing(6)
        operation_buttons.addWidget(self.continue_operation_button)
        operation_buttons.addWidget(self.skip_operation_button)
        operation_buttons.addWidget(self.abort_operation_button)
        operation_buttons.addStretch(1)

        operation_layout = QVBoxLayout(self.operation_group)
        operation_layout.setContentsMargins(6, 4, 6, 4)
        operation_layout.setSpacing(2)
        operation_layout.addWidget(self.operation_title_label)
        operation_layout.addWidget(self.operation_details_label)
        operation_layout.addLayout(operation_buttons)
        operation_layout.addWidget(self.operation_status_label)
        self.operation_group.hide()

        # Отдельная группа конфликтующих файлов внутри той же панели. Пока
        # конфликтов нет, группа скрыта; «Отметить разрешённым» доступно только
        # для пути из актуального списка unmerged-записей.
        self.conflicts_group = QGroupBox("Конфликтующие файлы", self)
        self.conflicts_group.setObjectName("changes_conflicts_group")
        conflicts_hint = QLabel(_CONFLICT_SECTION_HINT, self)
        conflicts_hint.setObjectName("changes_conflicts_hint")
        conflicts_hint.setWordWrap(True)
        conflicts_hint.setStyleSheet("color: #94a3b8;")
        self.conflicts_tree = QTreeWidget(self)
        self.conflicts_tree.setObjectName("changes_conflicts_tree")
        self.conflicts_tree.setHeaderLabels(["Файл", "Конфликт"])
        self.conflicts_tree.setRootIsDecorated(False)
        self.conflicts_tree.setUniformRowHeights(True)
        self.conflicts_tree.setAlternatingRowColors(True)
        self.conflicts_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.conflicts_tree.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.conflicts_tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.conflicts_tree.customContextMenuRequested.connect(
            self._show_conflicts_menu
        )
        conflicts_header = self.conflicts_tree.header()
        conflicts_header.setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        conflicts_header.setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        conflicts_layout = QVBoxLayout(self.conflicts_group)
        conflicts_layout.setContentsMargins(4, 4, 4, 4)
        conflicts_layout.setSpacing(2)
        conflicts_layout.addWidget(conflicts_hint)
        conflicts_layout.addWidget(self.conflicts_tree, 1)
        self.conflicts_group.hide()

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self.status_label, 1)
        header.addWidget(self.discard_button)
        header.addWidget(self.diff_button)
        header.addWidget(self.commit_button)
        header.addWidget(self.refresh_button)

        (
            self.unstaged_group,
            self.unstaged_tree,
            self.stage_button,
            self.stage_all_button,
        ) = self._make_section(
            "Unstaged",
            "unstaged_changes_group",
            _UNSTAGED_HINT,
            primary_text="Stage",
            primary_object_name="changes_stage_button",
            primary_tooltip=(
                "Добавить выделенные файлы в индекс (конфликты пропускаются)"
            ),
            primary_slot=self._request_stage_selected,
            bulk_text="Stage All",
            bulk_object_name="changes_stage_all_button",
            bulk_tooltip="Добавить в индекс все изменения (конфликты пропускаются)",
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
            _STAGED_HINT,
            primary_text="Unstage",
            primary_object_name="changes_unstage_button",
            primary_tooltip=(
                "Убрать выделенные файлы из индекса, сохранив изменения "
                "рабочей директории"
            ),
            primary_slot=self._request_unstage_selected,
            bulk_text="Unstage All",
            bulk_object_name="changes_unstage_all_button",
            bulk_tooltip=(
                "Убрать из индекса все файлы, сохранив изменения "
                "рабочей директории"
            ),
            bulk_slot=self._request_unstage_all,
        )

        self.unstaged_tree.itemSelectionChanged.connect(
            self._on_unstaged_selection_changed
        )
        self.staged_tree.itemSelectionChanged.connect(
            self._on_staged_selection_changed
        )

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setObjectName("changes_splitter")
        self.splitter.setChildrenCollapsible(False)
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
        changes_layout.addLayout(header)
        changes_layout.addWidget(self.operation_group)
        changes_layout.addWidget(self.conflicts_group)
        changes_layout.addWidget(self.splitter, 1)

        self.stash_panel = StashPanel(self)
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("changes_tabs")
        self.tabs.addTab(self.changes_page, "Изменения")
        self._stash_tab_index = self.tabs.addTab(self.stash_panel, "Stash")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self.stash_panel.refresh_requested.connect(self.stash_refresh_requested)
        self.stash_panel.create_requested.connect(self.stash_create_requested)
        self.stash_panel.show_requested.connect(self.stash_show_requested)
        self.stash_panel.apply_requested.connect(self.stash_apply_requested)
        self.stash_panel.pop_requested.connect(self.stash_pop_requested)
        self.stash_panel.drop_requested.connect(self.stash_drop_requested)
        self.stash_panel.selection_changed.connect(self.stash_selection_changed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(self.tabs, 1)

        self.clear()

    # --- публичный интерфейс ---

    def set_loading(self) -> None:
        """Состояние загрузки: списки заменяются сообщением, действия недоступны."""
        self._reset_files()
        self._loaded = False
        self._busy = False
        self._replace_tree(self.unstaged_tree, (), staged=False, text=_LOADING_TEXT)
        self._replace_tree(self.staged_tree, (), staged=True, text=_LOADING_TEXT)
        self._update_group_titles(loaded=False)
        self._update_conflicts()
        self._update_action_buttons()
        self.status_label.setText(_LOADING_TEXT)
        self.refresh_button.setEnabled(False)

    def set_changes(self, changes: Sequence[ChangedFile]) -> None:
        """Заполняет списки; при отсутствии изменений показывает пустое состояние."""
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
            text="Нет незакоммиченных изменений",
        )
        self._replace_tree(
            self.staged_tree,
            self._staged_files,
            staged=True,
            text="Нет файлов в индексе",
        )
        self._update_group_titles(loaded=True)
        self._update_conflicts()
        self._update_action_buttons()
        self.status_label.setText(_summary_text(self._unstaged_files, self._staged_files))
        self.refresh_button.setEnabled(True)

    def set_error(self, message: str) -> None:
        """Ошибка загрузки статуса: списки очищаются, причина видна в панели."""
        self._reset_files()
        self._loaded = False
        self._busy = False
        self._replace_tree(
            self.unstaged_tree, (), staged=False, text="Не удалось загрузить"
        )
        self._replace_tree(
            self.staged_tree, (), staged=True, text="Не удалось загрузить"
        )
        self._update_group_titles(loaded=False)
        self._update_conflicts()
        self._update_action_buttons()
        self.status_label.setText(message)
        self.refresh_button.setEnabled(True)

    def set_busy(self, busy: bool) -> None:
        """Блокирует действия, пока Application выполняет операцию с индексом."""
        self._busy = busy
        self._update_action_buttons()

    def set_operation_state(self, state: GitOperationState | None) -> None:
        """Показывает компактный блок операции и отдельную группу конфликтов.

        ``None`` скрывает блок. Для ``UNSUPPORTED``/``UNKNOWN`` показывается
        причина и предупреждение, а Continue/Skip/Abort скрыты; все действия
        записи панели блокируются. Presentation не вычисляет возможности — они
        приходят в ``GitOperationState`` из Application.
        """
        self._operation_state = state
        if state is None:
            self.operation_group.hide()
            self.conflicts_group.hide()
            self.operation_status_label.hide()
            self.operation_status_label.clear()
            self.stash_panel.set_operation_blocked(False)
            self._update_action_buttons()
            return

        self.operation_title_label.setText(operation_title_text(state))
        self.operation_details_label.setText(operation_details_text(state))
        supported = state.is_supported
        self.abort_operation_button.setVisible(supported)
        self.continue_operation_button.setVisible(supported)
        self.skip_operation_button.setVisible(supported)
        if not supported:
            self.operation_details_label.setStyleSheet(
                "color: #b91c1c; font-weight: 600;"
            )
        else:
            self.operation_details_label.setStyleSheet("color: #475569;")
        self.operation_group.show()
        self.stash_panel.set_operation_blocked(True)
        self._update_conflicts()
        self._update_action_buttons()

    def set_operation_status(self, message: str, *, error: bool = False) -> None:
        """Показывает итог действия с операцией (в том числе «конфликт не снят»)."""
        if not message:
            self.operation_status_label.clear()
            self.operation_status_label.hide()
            return
        self.operation_status_label.setText(message)
        self.operation_status_label.setStyleSheet(
            "color: #b91c1c;" if error else "color: #15803d;"
        )
        self.operation_status_label.show()

    def set_operation_blocked(self, blocked: bool) -> None:
        """Блокирует вкладку Stash на время активной операции.

        Отдельный признак нужен, потому что ``busy`` описывает конкретную
        выполняющуюся задачу, а операция может быть активной без задачи.
        """
        self.stash_panel.set_operation_blocked(blocked)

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
                tree.clearSelection()
                tree.setCurrentItem(tree.topLevelItem(index))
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
        self._operation_state = None
        self.operation_group.hide()
        self.conflicts_group.hide()
        self.operation_status_label.clear()
        self.operation_status_label.hide()
        self.stash_panel.set_operation_blocked(False)
        self._replace_tree(
            self.unstaged_tree, (), staged=False, text=_NOT_LOADED_TEXT
        )
        self._replace_tree(self.staged_tree, (), staged=True, text=_NOT_LOADED_TEXT)
        self._update_group_titles(loaded=False)
        self._update_conflicts()
        self._update_action_buttons()
        self.status_label.setText(_NOT_LOADED_TEXT)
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
            and self.status_label.text() == _CLEAN_TEXT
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
    ) -> tuple[QGroupBox, QTreeWidget, QPushButton, QPushButton]:
        group = QGroupBox(title)
        group.setObjectName(object_name)

        hint = QLabel(hint_text)
        hint.setObjectName(f"{object_name}_hint")
        hint.setStyleSheet("color: #94a3b8;")

        tree = QTreeWidget()
        tree.setObjectName(f"{object_name}_tree")
        tree.setHeaderLabels(["Файл", "Статус"])
        tree.setRootIsDecorated(False)
        tree.setUniformRowHeights(True)
        tree.setAlternatingRowColors(True)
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
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)
        layout.addWidget(hint)
        layout.addWidget(tree, 1)
        layout.addLayout(actions)
        return group, tree, primary, bulk

    def _make_action_button(
        self, text: str, object_name: str, tooltip: str, slot
    ) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(object_name)
        button.setToolTip(tooltip)
        button.clicked.connect(slot)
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
        else:
            for index, change in enumerate(files):
                item = QTreeWidgetItem(
                    [_display_path(change), _change_label(change, staged=staged)]
                )
                item.setToolTip(0, _display_path(change))
                item.setToolTip(1, _status_hint(change, staged=staged))
                item.setForeground(
                    1, QBrush(QColor(_status_color(change, staged=staged)))
                )
                item.setData(0, Qt.ItemDataRole.UserRole, index)
                tree.addTopLevelItem(item)
        tree.blockSignals(False)

    def _update_group_titles(self, *, loaded: bool) -> None:
        if loaded:
            self.unstaged_group.setTitle(f"Unstaged ({len(self._unstaged_files)})")
            self.staged_group.setTitle(f"Staged ({len(self._staged_files)})")
        else:
            self.unstaged_group.setTitle("Unstaged")
            self.staged_group.setTitle("Staged")

    def _update_action_buttons(self) -> None:
        """Доступность действий: выбрана подходящая секция и нет операции."""
        available = self._loaded and not self._busy
        writes_allowed = not operation_blocks_writes(self._operation_state)
        write_available = available and writes_allowed
        selected_files = self._selected_files
        selected = self._selected_file
        single_selection = len(selected_files) == 1 and selected is not None
        self.diff_button.setEnabled(available and single_selection)
        self.stage_button.setEnabled(
            write_available
            and bool(selected_files)
            and not self._selected_is_staged
            and any(change.can_stage for change in selected_files)
        )
        self.unstage_button.setEnabled(
            write_available
            and bool(selected_files)
            and self._selected_is_staged
            and any(change.is_staged for change in selected_files)
        )
        self.stage_all_button.setEnabled(
            write_available and any(change.can_stage for change in self._changes)
        )
        self.unstage_all_button.setEnabled(
            write_available and any(change.is_staged for change in self._changes)
        )
        # Отмена затрагивает файл целиком, а не секцию: одна кнопка в заголовке
        # действует на все выделенные строки в любом из двух списков.
        self.discard_button.setEnabled(
            write_available
            and any(change.can_discard for change in selected_files)
        )
        self.commit_button.setEnabled(
            write_available and any(change.is_staged for change in self._changes)
        )
        self.commit_button.setToolTip(self._commit_tooltip())
        self._update_operation_buttons(available=available)

    def _update_operation_buttons(self, *, available: bool) -> None:
        """Доступность Continue/Skip/Abort по возможностям из Application."""
        state = self._operation_state
        if state is None or not state.is_supported:
            self.continue_operation_button.setEnabled(False)
            self.skip_operation_button.setEnabled(False)
            self.abort_operation_button.setEnabled(False)
            return
        self.continue_operation_button.setEnabled(
            available and state.can_continue
        )
        self.skip_operation_button.setEnabled(available and state.can_skip)
        self.abort_operation_button.setEnabled(available and state.can_abort)
        self.continue_operation_button.setToolTip(
            "Продолжить операцию (без интерактивного редактора)."
            if state.can_continue
            else operation_continue_unavailable_text(state)
        )
        self.skip_operation_button.setToolTip(
            "Пропустить текущий шаг, не создавая пустой коммит."
            if state.can_skip
            else operation_skip_unavailable_text(state)
        )
        self.abort_operation_button.setToolTip(
            "Отменить операцию штатной командой Git (с подтверждением)."
            if state.can_abort
            else operation_abort_unavailable_text(state)
        )

    def _commit_tooltip(self) -> str:
        """Понятная причина, почему кнопка Commit недоступна."""
        if not self._loaded:
            return "Коммит недоступен: изменения не загружены."
        if self._busy:
            return "Выполняется операция с индексом…"
        if operation_blocks_writes(self._operation_state):
            return _OPERATION_BLOCKED_HINT
        if not any(change.is_staged for change in self._changes):
            return "Нет staged-изменений: добавьте файлы в индекс."
        return "Открыть окно создания коммита (только staged changes)."

    def _request_commit(self) -> None:
        if not self.commit_button.isEnabled():
            return
        self.commit_requested.emit()

    def _update_conflicts(self) -> None:
        """Заполняет отдельную группу конфликтующих файлов.

        Показываются путь (для rename/delete — старый → новый) и русская подпись
        ``ConflictType``. Группа видна только при наличии unmerged-записей;
        действие «Отметить разрешённым» доступно через контекстное меню.
        """
        tree = self.conflicts_tree
        tree.blockSignals(True)
        tree.clear()
        for change in self._conflicted_files:
            item = QTreeWidgetItem(
                [
                    _display_path(change),
                    conflict_type_text(change.conflict_type),
                ]
            )
            item.setToolTip(0, _display_path(change))
            item.setToolTip(1, _status_hint(change, staged=False))
            item.setData(0, Qt.ItemDataRole.UserRole, change.path)
            tree.addTopLevelItem(item)
        tree.blockSignals(False)
        self.conflicts_group.setTitle(
            f"Конфликтующие файлы ({len(self._conflicted_files)})"
        )
        self.conflicts_group.setVisible(bool(self._conflicted_files))

    def _show_conflicts_menu(self, position) -> None:
        """Контекстное меню конфликтующего файла: «Отметить разрешённым»."""
        state = self._operation_state
        if self._busy or state is None or not state.is_supported:
            return
        item = self.conflicts_tree.itemAt(position)
        if item is None:
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(path, str) or not path:
            return
        menu = QMenu(self)
        mark_action = menu.addAction(_MARK_RESOLVED_TEXT)
        chosen = menu.exec(
            self.conflicts_tree.viewport().mapToGlobal(position)
        )
        if chosen is mark_action:
            self.mark_resolved_requested.emit(path)

    def _request_operation_continue(self) -> None:
        if self._busy or not self.continue_operation_button.isEnabled():
            return
        self.operation_continue_requested.emit()

    def _request_operation_skip(self) -> None:
        if self._busy or not self.skip_operation_button.isEnabled():
            return
        self.operation_skip_requested.emit()

    def _request_operation_abort(self) -> None:
        if self._busy or not self.abort_operation_button.isEnabled():
            return
        self.operation_abort_requested.emit()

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
        return _CLEAN_TEXT
    return f"Вне индекса: {len(unstaged)} · В индексе: {len(staged)}"


def _display_path(change: ChangedFile) -> str:
    if change.old_path:
        return f"{change.old_path} → {change.path}"
    return change.path


def _change_label(change: ChangedFile, *, staged: bool) -> str:
    if change.is_conflicted:
        return "конфликт"
    if change.is_untracked:
        return "не отслеживается (папка)" if change.path.endswith("/") else "не отслеживается"
    change_type = change.staged_change if staged else change.unstaged_change
    if change_type is None:
        return ""
    return _CHANGE_LABELS.get(change_type, change_type.value)


def _status_hint(change: ChangedFile, *, staged: bool) -> str:
    if change.is_conflicted:
        return "Файл не согласован (unmerged): разрешите конфликт в Git"
    if change.is_untracked:
        return "Git не отслеживает этот файл"
    if staged:
        return "Изменение добавлено в индекс"
    return "Изменение ещё не добавлено в индекс"


def _status_color(change: ChangedFile, *, staged: bool) -> str:
    if change.is_conflicted:
        return _CONFLICT_COLOR
    if change.is_untracked:
        return _UNTRACKED_COLOR
    return _STAGED_COLOR if staged else _UNSTAGED_COLOR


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

    lines = [f"Всего файлов: {len(files)}"]
    for _change_type, label in _SCOPE_CATEGORY_ORDER:
        if counts.get(label):
            lines.append(f"• {label}: {counts[label]}")
    if counts.get(_UNTRACKED_CATEGORY):
        lines.append(f"• {_UNTRACKED_CATEGORY}: {counts[_UNTRACKED_CATEGORY]}")
    return "\n".join(lines)


def scope_details(files: Sequence[ChangedFile], *, staged: bool) -> str:
    """Построчный список файлов массовой операции для раздела «Подробнее»."""
    return "\n".join(
        f"{_change_label(change, staged=staged)}: {_display_path(change)}"
        for change in files
    )


def _scope_category(change: ChangedFile, *, staged: bool) -> str | None:
    if not staged and change.is_untracked:
        return _UNTRACKED_CATEGORY
    change_type = change.staged_change if staged else change.unstaged_change
    if change_type is None:
        return None
    return dict(_SCOPE_CATEGORY_ORDER).get(change_type, change_type.value)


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
        what = "каталог" if is_directory else "файл"
        removed = (
            "Каталог и всё его содержимое будут удалены с диска безвозвратно."
            if is_directory
            else "Файл будет удалён с диска безвозвратно."
        )
        return DiscardConfirmation(
            title="Discard Changes — удаление",
            question=f"Удалить неотслеживаемый {what} «{display_path}»?",
            warning=(
                f"Операция необратима: Git не отслеживает этот {what}, поэтому "
                "восстановить его из коммита невозможно. "
                f"{removed} Убедитесь, что данные больше не нужны."
            ),
            details=f"Путь: {change.path}",
        )

    warning_lines = [
        "Операция необратима: приложение не сможет восстановить отменённые "
        "изменения."
    ]
    if not has_head:
        warning_lines.append(
            "В репозитории ещё нет коммитов: файл будет убран из индекса и "
            "останется в рабочей директории как неотслеживаемый."
        )
    elif change.staged_change is FileChangeType.ADDED:
        warning_lines.append(
            "Файла нет в последнем коммите: он будет удалён из индекса и рабочей "
            "директории."
        )
    else:
        warning_lines.append(
            "Все незакоммиченные изменения (в индексе и рабочей директории) будут "
            "отменены: файл вернётся к состоянию последнего коммита (HEAD)."
        )
    details_lines = [f"Текущий путь: {change.path}"]
    if change.old_path:
        details_lines.append(f"Прежний путь: {change.old_path}")
    details_lines.append(
        "Git: git restore --source=HEAD --staged --worktree -- <путь>"
    )
    return DiscardConfirmation(
        title="Discard Changes",
        question=f"Отменить все незакоммиченные изменения файла «{_display_path(change)}»?",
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
        "Операция необратима: приложение не сможет восстановить отменённые "
        "изменения."
    ]
    if not has_head:
        warning_lines.append(
            "В репозитории ещё нет коммитов: отслеживаемые файлы будут убраны из "
            "индекса и останутся в рабочей директории как неотслеживаемые."
        )
    if tracked:
        warning_lines.append(
            f"Отслеживаемые файлы ({len(tracked)}): все незакоммиченные изменения "
            "(в индексе и рабочей директории) будут отменены, файлы вернутся к "
            "состоянию последнего коммита (HEAD). Файлов, которых нет в HEAD, "
            "это тоже касается: они будут удалены."
        )
    if untracked:
        warning_lines.append(
            f"Неотслеживаемые файлы и каталоги ({len(untracked)}): будут удалены "
            "с диска безвозвратно — восстановить их из коммита невозможно."
        )

    details_lines = [f"Всего файлов: {len(changes)}"]
    for change in changes:
        if change.is_untracked:
            action = "неотслеживаемый: файл будет удалён с диска"
        else:
            action = (
                "изменения будут отменены "
                "(git restore --source=HEAD --staged --worktree -- путь)"
            )
        details_lines.append(f"• {_display_path(change)} — {action}")

    return DiscardConfirmation(
        title=(
            f"Discard Changes — {len(changes)} "
            f"{_files_word(len(changes))}"
        ),
        question=(
            f"Отменить все незакоммиченные изменения выбранных файлов "
            f"({len(changes)})?"
        ),
        warning="\n\n".join(warning_lines),
        details="\n".join(details_lines),
    )


def _files_word(count: int) -> str:
    """Русская форма слова «файл» для заголовка подтверждения."""
    if count % 10 == 1 and count % 100 != 11:
        return "файл"
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return "файла"
    return "файлов"
