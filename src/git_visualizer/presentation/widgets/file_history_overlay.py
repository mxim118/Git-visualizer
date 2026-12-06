"""Overlay истории одного файла (FR-HIST-10).

Окно показывает стартовый коммит, путь файла и записи истории от нового коммита
к старому: дату, автора, subject, статус и путь в соответствующей версии. Git
здесь не запускается: данные приходят из ``HistoryService.get_file_history``.
Выбор обычной записи сообщается сигналом ``entry_diff_requested``; diff
открывается существующим ``DiffOverlay`` отдельным входом для исторического
изменения. Для записи без определённого изменения (``change_type=None``) diff не
предлагается — она показывается как «изменение при слиянии». Состояния окна —
загрузка, успех, пустой результат и ошибка; панели и splitter-ы не меняются.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.application.services.history_service import FileHistoryPage
from git_visualizer.domain.models import Commit, FileHistoryEntry
from git_visualizer.presentation.file_history_texts import (
    EMPTY_HISTORY_TEXT,
    NO_DIFF_FOR_MERGE_TEXT,
    file_history_count_text,
    file_history_date_text,
    file_history_entry_path_text,
    file_history_overlay_title,
    file_history_path_text,
    file_history_start_text,
    file_history_status_text,
)

_INFO_COLOR = "#64748b"
_ERROR_COLOR = "#b91c1c"
_CARD_WIDTH = 1040
_CARD_MIN_WIDTH = 620
_CARD_MIN_HEIGHT = 460

_COLUMNS = ("Дата", "Автор", "Коммит", "Сообщение", "Статус", "Путь")
_DATE_COLUMN = 0
_AUTHOR_COLUMN = 1
_COMMIT_COLUMN = 2
_SUBJECT_COLUMN = 3
_STATUS_COLUMN = 4
_PATH_COLUMN = 5


class FileHistoryOverlay(QWidget):
    """Окно истории файла: список записей и переход к историческому diff."""

    close_requested = Signal()
    entry_diff_requested = Signal(object)  # FileHistoryEntry
    load_more_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("file_history_overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "#file_history_overlay { background: rgba(15, 23, 42, 110); }"
        )
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._start_commit: Commit | None = None
        self._path: str | None = None
        self._entries: list[FileHistoryEntry] = []
        self._has_more = False
        self._loading = False
        self._loading_more = False

        self.card = QFrame(self)
        self.card.setObjectName("file_history_overlay_card")
        self.card.setStyleSheet(
            "#file_history_overlay_card {"
            "  background: #ffffff;"
            "  border: 1px solid #94a3b8;"
            "  border-radius: 8px;"
            "}"
        )
        self.card.setFixedWidth(_CARD_WIDTH)
        self.card.setMinimumHeight(_CARD_MIN_HEIGHT)

        self.title_label = QLabel(file_history_overlay_title(), self.card)
        self.title_label.setObjectName("file_history_overlay_title")
        self.title_label.setStyleSheet("font-weight: 600; font-size: 14px;")

        self.close_button = QPushButton("✕", self.card)
        self.close_button.setObjectName("file_history_overlay_close")
        self.close_button.setFixedSize(28, 28)
        self.close_button.setToolTip("Закрыть историю файла (Esc)")
        self.close_button.clicked.connect(self._close)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.close_button)

        self.path_label = QLabel(self.card)
        self.path_label.setObjectName("file_history_path")
        self.path_label.setWordWrap(True)
        self.path_label.setStyleSheet("color: #334155;")

        self.start_label = QLabel(self.card)
        self.start_label.setObjectName("file_history_start")
        self.start_label.setWordWrap(True)
        self.start_label.setStyleSheet("color: #334155;")

        self.status_label = QLabel(self.card)
        self.status_label.setObjectName("file_history_status")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(f"color: {_INFO_COLOR};")
        self.status_label.hide()

        self.entries_tree = QTreeWidget(self.card)
        self.entries_tree.setObjectName("file_history_entries")
        self.entries_tree.setHeaderLabels(list(_COLUMNS))
        self.entries_tree.setRootIsDecorated(False)
        self.entries_tree.setUniformRowHeights(True)
        self.entries_tree.setAlternatingRowColors(True)
        self.entries_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.entries_tree.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.entries_tree.itemSelectionChanged.connect(self._update_state)
        self.entries_tree.itemDoubleClicked.connect(
            lambda _item, _column: self._request_entry_diff()
        )
        header_view = self.entries_tree.header()
        header_view.setSectionResizeMode(
            _SUBJECT_COLUMN, QHeaderView.ResizeMode.Stretch
        )
        header_view.setSectionResizeMode(
            _PATH_COLUMN, QHeaderView.ResizeMode.Stretch
        )
        for column in (_DATE_COLUMN, _AUTHOR_COLUMN, _COMMIT_COLUMN, _STATUS_COLUMN):
            header_view.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )

        self.open_diff_button = QPushButton("Открыть diff", self.card)
        self.open_diff_button.setObjectName("file_history_open_diff")
        self.open_diff_button.clicked.connect(self._request_entry_diff)

        self.load_more_button = QPushButton("Загрузить ещё", self.card)
        self.load_more_button.setObjectName("file_history_load_more")
        self.load_more_button.clicked.connect(self._request_load_more)
        self.load_more_button.hide()

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.open_diff_button)
        buttons.addWidget(self.load_more_button)
        buttons.addStretch(1)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)
        card_layout.addLayout(header)
        card_layout.addWidget(self.path_label)
        card_layout.addWidget(self.start_label)
        card_layout.addWidget(self.status_label)
        card_layout.addWidget(self.entries_tree, 1)
        card_layout.addLayout(buttons)

        centered = QHBoxLayout()
        centered.setContentsMargins(0, 0, 0, 0)
        centered.addStretch(1)
        centered.addWidget(self.card)
        centered.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch(1)
        layout.addLayout(centered)
        layout.addStretch(1)

        self._escape_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self._escape_shortcut.activated.connect(self._close)

        self._update_state()
        self.hide()

    # --- публичный интерфейс ---

    def show_loading(self, commit: Commit, path: str) -> None:
        """Открывает окно и показывает, что история файла загружается."""
        self._set_context(commit, path)
        self._loading = True
        self._loading_more = False
        self._entries = []
        self._has_more = False
        self.entries_tree.clear()
        self._set_status("Загрузка истории файла…", error=False)
        self._sync_buttons()
        self._open()
        self._update_state()

    def show_history(
        self,
        commit: Commit,
        path: str,
        page: FileHistoryPage,
        *,
        append: bool = False,
    ) -> None:
        """Показывает страницу истории; ``append`` дописывает следующую страницу."""
        self._set_context(commit, path)
        self._loading = False
        self._loading_more = False
        if not append:
            self._entries = []
            self.entries_tree.clear()
        self._entries.extend(page.entries)
        self._has_more = page.has_more
        for entry in page.entries:
            self._append_row(entry)
        if self._entries:
            self._set_status(file_history_count_text(len(self._entries)), error=False)
        else:
            self._set_status(EMPTY_HISTORY_TEXT, error=False)
        self._sync_buttons()
        self._open()
        self._update_state()

    def show_error(self, commit: Commit, path: str, message: str) -> None:
        """Показывает ошибку истории файла, не оставляя прежний список."""
        self._set_context(commit, path)
        self._loading = False
        self._loading_more = False
        self._entries = []
        self._has_more = False
        self.entries_tree.clear()
        self._set_status(message, error=True)
        self._sync_buttons()
        self._open()
        self._update_state()

    def set_loading_more(self, loading: bool) -> None:
        """Показывает загрузку следующей страницы, оставляя прежние записи."""
        self._loading_more = loading
        self._sync_buttons()
        self._update_state()

    def hide_overlay(self) -> None:
        """Скрывает окно, не стирая записи (закрытие представления)."""
        self.hide()

    def reset(self) -> None:
        """Сбрасывает состояние; вызывается при смене/закрытии репозитория."""
        self._start_commit = None
        self._path = None
        self._entries = []
        self._has_more = False
        self._loading = False
        self._loading_more = False
        self.entries_tree.clear()
        self.path_label.clear()
        self.start_label.clear()
        self._set_status("", error=False, visible=False)
        self._sync_buttons()
        self.hide()

    @property
    def start_commit(self) -> Commit | None:
        return self._start_commit

    @property
    def path(self) -> str | None:
        return self._path

    @property
    def entries(self) -> tuple[FileHistoryEntry, ...]:
        return tuple(self._entries)

    @property
    def has_more(self) -> bool:
        return self._has_more

    @property
    def is_loading(self) -> bool:
        return self._loading

    @property
    def is_loading_more(self) -> bool:
        return self._loading_more

    @property
    def selected_entry(self) -> FileHistoryEntry | None:
        item = self.entries_tree.currentItem()
        if item is None:
            return None
        index = item.data(_DATE_COLUMN, Qt.ItemDataRole.UserRole)
        if not isinstance(index, int) or not 0 <= index < len(self._entries):
            return None
        return self._entries[index]

    # --- внутренняя реализация ---

    def _set_context(self, commit: Commit, path: str) -> None:
        self._start_commit = commit
        self._path = path
        self.path_label.setText(file_history_path_text(path))
        self.path_label.setToolTip(path)
        self.start_label.setText(file_history_start_text(commit))
        self.start_label.setToolTip(commit.hash)

    def _append_row(self, entry: FileHistoryEntry) -> None:
        item = QTreeWidgetItem(
            [
                file_history_date_text(entry.commit.committed_at),
                entry.commit.author_name,
                entry.commit.short_hash,
                entry.commit.subject,
                file_history_status_text(entry),
                file_history_entry_path_text(entry),
            ]
        )
        index = self.entries_tree.topLevelItemCount()
        item.setData(_DATE_COLUMN, Qt.ItemDataRole.UserRole, index)
        item.setToolTip(_COMMIT_COLUMN, entry.commit.hash)
        item.setToolTip(_PATH_COLUMN, entry.path)
        if entry.change_type is None:
            item.setToolTip(_STATUS_COLUMN, NO_DIFF_FOR_MERGE_TEXT)
        self.entries_tree.addTopLevelItem(item)

    def _set_status(
        self, message: str, *, error: bool, visible: bool = True
    ) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet(
            f"color: {_ERROR_COLOR if error else _INFO_COLOR};"
        )
        self.status_label.setVisible(visible)

    def _sync_buttons(self) -> None:
        self.load_more_button.setVisible(self._has_more and not self._loading)
        self.load_more_button.setEnabled(
            self._has_more and not self._loading and not self._loading_more
        )
        self.load_more_button.setToolTip(
            "Загрузить следующую страницу истории файла."
            if self._has_more and not self._loading_more
            else "Следующая страница уже загружается."
        )

    def _update_state(self) -> None:
        entry = self.selected_entry
        can_open_diff = (
            entry is not None and entry.change_type is not None and not self._loading
        )
        self.open_diff_button.setEnabled(can_open_diff)
        if entry is None:
            hint = "Выберите запись в списке."
        elif entry.change_type is None:
            hint = NO_DIFF_FOR_MERGE_TEXT
        else:
            hint = "Открыть diff выбранной записи истории файла."
        self.open_diff_button.setToolTip(hint)

    def _request_entry_diff(self) -> None:
        if not self.open_diff_button.isEnabled():
            return
        entry = self.selected_entry
        if entry is not None:
            self.entry_diff_requested.emit(entry)

    def _request_load_more(self) -> None:
        if not self.load_more_button.isEnabled():
            return
        self.load_more_requested.emit()

    def _close(self) -> None:
        self.hide()
        self.close_requested.emit()

    def _open(self) -> None:
        self._fit_parent()
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _fit_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.setGeometry(parent.rect())
        width = max(_CARD_MIN_WIDTH, min(_CARD_WIDTH, parent.rect().width() - 40))
        self.card.setFixedWidth(width)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._fit_parent()
        super().showEvent(event)
