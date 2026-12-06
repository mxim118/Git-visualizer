"""Немодальное окно поиска коммитов поверх рабочего пространства (FR-HIST-09).

Виджет только передаёт пользовательский ввод и отображает готовые результаты:
Git из Presentation не запускается. Состояния окна — начальное, поиск, результаты,
пусто, ошибка и загрузка следующей страницы. Последний запрос не стирается при
закрытии окна: при повторном открытии он восстанавливается, пока открыт тот же
репозиторий (смена репозитория вызывает ``reset``).

Действия сообщаются сигналами: ``search_requested(query)`` — «Найти»,
``load_more_requested`` — «Загрузить ещё», ``show_on_graph_requested(hash)`` —
«Показать на графе». Переход к коммиту, догрузку истории и отбрасывание
устаревших результатов выполняет MainWindow/Controller.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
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

from git_visualizer.domain.models import Commit
from git_visualizer.presentation.search_texts import (
    SEARCH_INITIAL_HINT,
    SEARCH_LOADING_MORE_TEXT,
    SEARCH_LOADING_TEXT,
    SEARCH_REVEALING_TEXT,
    format_commit_date,
    search_empty_text,
    search_match_preview,
    search_results_status,
)
from git_visualizer.presentation.widgets.commit_details_panel import _format_refs

_INFO_COLOR = "#64748b"
_ERROR_COLOR = "#b91c1c"
_CARD_WIDTH = 980
_CARD_MIN_WIDTH = 460
_CARD_MIN_HEIGHT = 520

_RESULT_COLUMNS = ("Коммит", "Сообщение", "Автор", "Дата", "Refs", "Совпадение")
_HASH_COLUMN = 0
_SUBJECT_COLUMN = 1
_PREVIEW_COLUMN = 5


class SearchOverlay(QWidget):
    """Окно поиска коммитов: поле запроса, результаты и действия."""

    search_requested = Signal(str)  # пользовательский запрос как есть
    load_more_requested = Signal()
    show_on_graph_requested = Signal(str)  # hash выбранного коммита

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("search_overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("#search_overlay { background: rgba(15, 23, 42, 110); }")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._results: tuple[Commit, ...] = ()
        self._query = ""
        self._has_more = False
        self._loading = False
        self._revealing = False

        self.card = QFrame(self)
        self.card.setObjectName("search_overlay_card")
        self.card.setStyleSheet(
            "#search_overlay_card {"
            "  background: #ffffff;"
            "  border: 1px solid #94a3b8;"
            "  border-radius: 8px;"
            "}"
        )
        self.card.setFixedWidth(_CARD_WIDTH)
        self.card.setMinimumHeight(_CARD_MIN_HEIGHT)

        title = QLabel("Поиск коммитов", self.card)
        title.setObjectName("search_overlay_title")
        title.setStyleSheet("font-weight: 600; font-size: 14px;")

        self.query_edit = QLineEdit(self.card)
        self.query_edit.setObjectName("search_overlay_query")
        self.query_edit.setPlaceholderText("Текст сообщения коммита (subject или body)")
        self.query_edit.setAccessibleName("Запрос поиска коммитов")
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.textChanged.connect(self._update_state)
        self.query_edit.returnPressed.connect(self._submit)

        self.search_button = QPushButton("Найти", self.card)
        self.search_button.setObjectName("search_overlay_search")
        self.search_button.clicked.connect(self._submit)

        query_row = QHBoxLayout()
        query_row.setContentsMargins(0, 0, 0, 0)
        query_row.setSpacing(8)
        query_row.addWidget(self.query_edit, 1)
        query_row.addWidget(self.search_button)

        self.status_label = QLabel(SEARCH_INITIAL_HINT, self.card)
        self.status_label.setObjectName("search_overlay_status")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(f"color: {_INFO_COLOR};")

        self.results_tree = QTreeWidget(self.card)
        self.results_tree.setObjectName("search_overlay_results")
        self.results_tree.setHeaderLabels(list(_RESULT_COLUMNS))
        self.results_tree.setRootIsDecorated(False)
        self.results_tree.setUniformRowHeights(True)
        self.results_tree.setAlternatingRowColors(True)
        self.results_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.results_tree.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.results_tree.itemSelectionChanged.connect(self._update_state)
        header = self.results_tree.header()
        for column in (
            _HASH_COLUMN,
            2,  # автор
            3,  # дата
            4,  # refs
        ):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_SUBJECT_COLUMN, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_PREVIEW_COLUMN, QHeaderView.ResizeMode.Stretch)

        self.show_on_graph_button = QPushButton("Показать на графе", self.card)
        self.show_on_graph_button.setObjectName("search_overlay_show_on_graph")
        self.show_on_graph_button.clicked.connect(self._request_show_on_graph)

        self.load_more_button = QPushButton("Загрузить ещё", self.card)
        self.load_more_button.setObjectName("search_overlay_load_more")
        self.load_more_button.clicked.connect(self._request_load_more)

        self.close_button = QPushButton("Закрыть", self.card)
        self.close_button.setObjectName("search_overlay_close")
        self.close_button.clicked.connect(self._close)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.show_on_graph_button)
        buttons.addWidget(self.load_more_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(10)
        card_layout.addWidget(title)
        card_layout.addLayout(query_row)
        card_layout.addWidget(self.status_label)
        card_layout.addWidget(self.results_tree, 1)
        card_layout.addLayout(buttons)

        # Карточка по центру затемнённой области поверх всего главного окна.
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

    def show_overlay(self) -> None:
        """Открывает окно; последний запрос восстанавливается в поле ввода."""
        self._loading = False
        self._revealing = False
        self._reset_results()
        if self.query_edit.text().strip():
            self._set_status(
                "Запрос восстановлен: нажмите «Найти», чтобы выполнить поиск заново."
            )
        else:
            self._set_status(SEARCH_INITIAL_HINT)
        self._fit_parent()
        self.show()
        self.raise_()
        self.query_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.query_edit.selectAll()
        self._update_state()

    def hide_overlay(self) -> None:
        """Закрывает окно, не стирая запрос (он понадобится при повторном открытии)."""
        self._loading = False
        self._revealing = False
        self._update_state()
        self.hide()

    def reset(self) -> None:
        """Сбрасывает запрос и результаты; вызывается при смене репозитория."""
        self._loading = False
        self._revealing = False
        self.query_edit.clear()
        self._query = ""
        self._reset_results()
        self._set_status(SEARCH_INITIAL_HINT)
        self._update_state()
        self.hide()

    def set_searching(self) -> None:
        """Состояние «поиск»: предыдущая выдача больше не актуальна."""
        self._loading = True
        self._revealing = False
        self._reset_results()
        self._set_status(SEARCH_LOADING_TEXT)
        self._update_state()

    def set_loading_more(self, loading: bool) -> None:
        """Блокирует страницу, пока загружается следующая."""
        self._loading = loading
        self._revealing = False
        if loading:
            self._set_status(SEARCH_LOADING_MORE_TEXT)
        self._update_state()

    def set_revealing(self) -> None:
        """Состояние перехода к коммиту на графе; догрузка истории идёт фоном."""
        self._loading = False
        self._revealing = True
        self._set_status(SEARCH_REVEALING_TEXT)
        self._update_state()

    def set_results(
        self,
        commits: Sequence[Commit],
        *,
        query: str,
        has_more: bool,
        append: bool,
    ) -> None:
        """Показывает страницу результатов, добавляя её к уже показанным.

        ``append=False`` заменяет выдачу (новый запрос), ``append=True`` дописывает
        следующую страницу к уже отображённым результатам.
        """
        if not append:
            self._reset_results()
        self._query = query
        self._loading = False
        self._revealing = False
        for commit in commits:
            self._append_row(commit, query)
        self._results = (*self._results, *commits)
        self._has_more = has_more
        if self._results:
            self._set_status(
                search_results_status(len(self._results), has_more=has_more)
            )
        else:
            self._set_status(search_empty_text(query))
        self._update_state()

    def set_error(self, message: str) -> None:
        """Состояние ошибки: выдача не заменяется, действие можно повторить."""
        self._loading = False
        self._revealing = False
        self._set_status(message, error=True)
        self._update_state()

    def show_status(self, message: str) -> None:
        """Показывает ход перехода (например, сколько коммитов уже загружено)."""
        self._set_status(message)
        self._update_state()

    @property
    def query(self) -> str:
        return self.query_edit.text()

    @property
    def result_count(self) -> int:
        return len(self._results)

    @property
    def has_more(self) -> bool:
        return self._has_more

    @property
    def is_loading(self) -> bool:
        return self._loading

    @property
    def is_revealing(self) -> bool:
        return self._revealing

    @property
    def selected_commit_hash(self) -> str | None:
        item = self.results_tree.currentItem()
        if item is None:
            return None
        value = item.data(0, Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) else None

    # --- внутренняя реализация ---

    def _append_row(self, commit: Commit, query: str) -> None:
        preview = search_match_preview(commit, query)
        item = QTreeWidgetItem(
            [
                commit.short_hash,
                commit.subject,
                commit.author_name,
                format_commit_date(commit),
                _format_refs(commit.refs),
                preview,
            ]
        )
        item.setData(0, Qt.ItemDataRole.UserRole, commit.hash)
        item.setToolTip(0, commit.hash)
        item.setToolTip(_SUBJECT_COLUMN, commit.subject)
        item.setToolTip(_PREVIEW_COLUMN, preview)
        self.results_tree.addTopLevelItem(item)

    def _reset_results(self) -> None:
        self.results_tree.clear()
        self._results = ()
        self._has_more = False

    def _set_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet(
            f"color: {_ERROR_COLOR if error else _INFO_COLOR};"
        )

    def _update_state(self) -> None:
        idle = not self._loading and not self._revealing
        self.query_edit.setEnabled(idle)
        self.search_button.setEnabled(idle)
        selected = self.selected_commit_hash
        self.show_on_graph_button.setEnabled(selected is not None and idle)
        self.show_on_graph_button.setToolTip(
            "Открыть выбранный коммит на графе."
            if selected is not None
            else "Выберите результат в списке."
        )
        # Кнопка есть только при продолжении: следующих страниц может не быть.
        self.load_more_button.setVisible(self._has_more)
        self.load_more_button.setEnabled(self._has_more and idle)

    def _submit(self) -> None:
        if not self.search_button.isEnabled():
            return
        self.search_requested.emit(self.query_edit.text())

    def _request_load_more(self) -> None:
        if not self.load_more_button.isEnabled():
            return
        self.load_more_requested.emit()

    def _request_show_on_graph(self) -> None:
        if not self.show_on_graph_button.isEnabled():
            return
        commit_hash = self.selected_commit_hash
        if commit_hash is not None:
            self.show_on_graph_requested.emit(commit_hash)

    def _close(self) -> None:
        self.hide_overlay()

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

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.key() == Qt.Key.Key_Escape:
            self._close()
            event.accept()
            return
        super().keyPressEvent(event)
