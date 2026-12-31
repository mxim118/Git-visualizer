"""Немодальное окно поиска коммитов поверх рабочего пространства (FR-HIST-09).

Виджет только передаёт пользовательский ввод и отображает готовые результаты:
Git из Presentation не запускается. Состояния окна — начальное, поиск, результаты,
пусто, ошибка и загрузка следующей страницы. Последний ввод и дополнительные фильтры не стираются при
закрытии окна: при повторном открытии они восстанавливаются, пока открыт тот же
репозиторий (смена репозитория вызывает ``reset``).

Действия сообщаются сигналами: ``search_requested(query)`` — «Найти»,
``load_more_requested`` — «Загрузить ещё», ``show_on_graph_requested(hash)`` —
«Показать на графе». Переход к коммиту, догрузку истории и отбрасывание
устаревших результатов выполняет MainWindow/Controller.
"""

from __future__ import annotations
from git_visualizer.localization import tr, translated_static

from git_visualizer.presentation.theme import toned_style
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel
from git_visualizer.presentation.widgets.quiet_inputs import QuietCheckBox, QuietComboBox, QuietDateEdit

from git_visualizer.presentation.widgets.window_style import (
    style_backdrop, style_card, style_title, card_layout as make_card_layout, fit_overlay,
)

from collections.abc import Sequence
import html

from git_visualizer.presentation.typography import mono_font
from PySide6.QtCore import QDate, QEvent, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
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

from git_visualizer.domain.models import Branch, Commit
from git_visualizer.domain.models.search import SearchFilters, SearchQuery
from git_visualizer.presentation.search_texts import (
    SEARCH_INITIAL_HINT,
    SEARCH_DATES_WARNING,
    advanced_search_summary,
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
_CARD_MIN_HEIGHT = 520

_RESULT_COLUMNS = ("Коммит", "Сообщение", "Автор", "Дата", "Refs", "Совпадение")
_HASH_COLUMN = 0
_SUBJECT_COLUMN = 1
_PREVIEW_COLUMN = 5


class SearchOverlay(QWidget):
    """Окно поиска коммитов: поле запроса, результаты и действия."""

    search_requested = Signal(str)  # пользовательский запрос как есть
    advanced_search_requested = Signal(object)  # SearchFilters
    reset_requested = Signal()
    close_requested = Signal()
    load_more_requested = Signal()
    show_on_graph_requested = Signal(str)  # hash выбранного коммита

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("search_overlay")
        style_backdrop(self)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._results: tuple[Commit, ...] = ()
        self._query = ""
        self._prepared_query: SearchQuery | None = None
        self._has_more = False
        self._loading = False
        self._revealing = False

        self.card = QFrame(self)
        self.card.setObjectName("search_overlay_card")
        style_card(self.card)
        self.card.setFixedWidth(_CARD_WIDTH)
        self.card.setMinimumHeight(_CARD_MIN_HEIGHT)

        title = QLabel(tr('Поиск коммитов'), self.card)
        title.setObjectName("search_overlay_title")
        style_title(title)

        self.query_edit = QLineEdit(self.card)
        self.query_edit.setObjectName("search_overlay_query")
        self.query_edit.setPlaceholderText(tr('Текст сообщения коммита (subject или body)'))
        self.query_edit.setAccessibleName(tr('Запрос поиска коммитов'))
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.textChanged.connect(self._update_state)
        self.query_edit.returnPressed.connect(self._submit)

        self.search_button = QPushButton(tr('Найти'), self.card)
        self.search_button.setObjectName("search_overlay_search")
        self.search_button.setProperty("primary", True)
        self.search_button.clicked.connect(self._submit)

        self.filters_button = QPushButton(tr('Фильтры'), self.card)
        self.filters_button.setObjectName("search_overlay_filters")
        self.filters_button.setCheckable(True)
        self.reset_button = QPushButton(tr('Сбросить'), self.card)
        self.reset_button.setObjectName("search_overlay_reset")
        self.reset_button.clicked.connect(self._reset_controls)
        query_row = QHBoxLayout()
        query_row.setContentsMargins(0, 0, 0, 0)
        query_row.setSpacing(8)
        query_row.addWidget(self.query_edit, 1)
        query_row.addWidget(self.search_button)
        query_row.addWidget(self.filters_button)
        query_row.addWidget(self.reset_button)

        self.filters_panel = QWidget(self.card)
        self.filters_panel.setObjectName("search_filters_panel")
        self.author_edit = QLineEdit(self.filters_panel)
        self.author_edit.setObjectName("search_author")
        self.author_edit.setPlaceholderText(tr('Имя или почта автора'))
        self.author_edit.setClearButtonEnabled(True)
        self.author_edit.returnPressed.connect(self._submit)
        self.author_edit.textChanged.connect(self._update_state)
        self.from_check = QuietCheckBox(tr('С'), self.filters_panel)
        self.from_check.setObjectName("search_date_from_enabled")
        self.to_check = QuietCheckBox(tr('По'), self.filters_panel)
        self.to_check.setObjectName("search_date_to_enabled")
        self.from_date = QuietDateEdit(QDate.currentDate(), self.filters_panel)
        self.from_date.setObjectName("search_date_from")
        self.to_date = QuietDateEdit(QDate.currentDate(), self.filters_panel)
        self.to_date.setObjectName("search_date_to")
        for check, edit in ((self.from_check, self.from_date), (self.to_check, self.to_date)):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("dd.MM.yyyy")
            edit.setEnabled(False)
            edit.installEventFilter(self)
            edit.lineEdit().installEventFilter(self)
            check.toggled.connect(self._update_state)
            edit.dateChanged.connect(self._update_state)
        dates = QHBoxLayout()
        dates.setSpacing(6)
        dates.addWidget(self.from_check)
        dates.addWidget(self.from_date)
        dates.addSpacing(10)
        dates.addWidget(self.to_check)
        dates.addWidget(self.to_date)
        dates.addStretch(1)
        self.branch_combo = QuietComboBox(self.filters_panel)
        self.branch_combo.setObjectName("search_branch")
        self.branch_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.branch_combo.setMinimumContentsLength(25)
        self.branch_combo.addItem(tr('Все ветки и теги'), None)
        self.branch_combo.currentIndexChanged.connect(self._update_state)
        form = QFormLayout(self.filters_panel)
        form.setContentsMargins(0, 4, 0, 2)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)
        form.addRow(tr('Автор:'), self.author_edit)
        form.addRow(tr('Дата коммитера:'), dates)
        form.addRow(tr('Ветка:'), self.branch_combo)
        self.filters_panel.hide()
        self.filters_button.toggled.connect(self.filters_panel.setVisible)
        self.date_warning = QLabel(tr(SEARCH_DATES_WARNING), self.card)
        self.date_warning.setObjectName("search_dates_warning")
        self.date_warning.setWordWrap(True)
        toned_style(self.date_warning, "color: #92400e;")
        self.date_warning.hide()
        self.active_query_label = QLabel(self.card)
        self.active_query_label.setObjectName("search_active_filters")
        self.active_query_label.setTextFormat(Qt.TextFormat.PlainText)
        self.active_query_label.setWordWrap(True)
        self.active_query_label.hide()

        self.status_label = ShimmerLabel(tr(SEARCH_INITIAL_HINT), self.card)
        self.status_label.setObjectName("search_overlay_status")
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        toned_style(self.status_label, f"color: {_INFO_COLOR};")

        self.results_tree = QTreeWidget(self.card)
        self.results_tree.setObjectName("search_overlay_results")
        self.results_tree.setHeaderLabels(list(translated_static(_RESULT_COLUMNS)))
        self.results_tree.setRootIsDecorated(False)
        self.results_tree.setUniformRowHeights(True)
        self.results_tree.setProperty('quietList', True)
        self.results_tree.setMouseTracking(True)
        self.results_tree.setAlternatingRowColors(False)
        self.results_tree.setIndentation(0)
        self.results_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.results_tree.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.results_tree.itemSelectionChanged.connect(self._update_state)
        self.results_tree.itemActivated.connect(lambda *_: self._request_show_on_graph())
        self.results_tree.installEventFilter(self)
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

        self.show_on_graph_button = QPushButton(tr('Показать на графе'), self.card)
        self.show_on_graph_button.setObjectName("search_overlay_show_on_graph")
        self.show_on_graph_button.clicked.connect(self._request_show_on_graph)

        self.load_more_button = QPushButton(tr('Загрузить ещё'), self.card)
        self.load_more_button.setObjectName("search_overlay_load_more")
        self.load_more_button.clicked.connect(self._request_load_more)

        self.close_button = QPushButton(tr('Закрыть'), self.card)
        self.close_button.setObjectName("search_overlay_close")
        self.close_button.clicked.connect(self._close)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.show_on_graph_button)
        buttons.addWidget(self.load_more_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)

        card_layout = make_card_layout(self.card)
        card_layout.addWidget(title)
        card_layout.addLayout(query_row)
        card_layout.addWidget(self.filters_panel)
        card_layout.addWidget(self.date_warning)
        card_layout.addWidget(self.active_query_label)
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
        for widget in (self.query_edit, self.author_edit, self.branch_combo):
            widget.installEventFilter(self)

        self._update_state()
        self.hide()

    # --- публичный интерфейс ---

    def set_branches(self, branches: Sequence[Branch], *, preserve_missing: bool = False) -> None:
        selected = self.branch_combo.currentData()
        previous = self.branch_combo.blockSignals(True)
        self.branch_combo.clear()
        self.branch_combo.addItem(tr('Все ветки и теги'), None)
        for branch in branches:
            if branch.is_comparable:
                self.branch_combo.addItem(branch.ref_name, branch.ref_name)
                self.branch_combo.setItemData(self.branch_combo.count() - 1, branch.commit_hash,
                                              Qt.ItemDataRole.ToolTipRole)
        index = self.branch_combo.findData(selected) if selected is not None else 0
        if preserve_missing and selected is not None and index < 0:
            self.branch_combo.addItem(tr('{0} (недоступна)', selected), selected)
            index = self.branch_combo.count() - 1
        self.branch_combo.setCurrentIndex(max(0, index))
        self.branch_combo.blockSignals(previous)
        self._update_state()

    def filters(self) -> SearchFilters:
        return SearchFilters(text=self.query_edit.text(), author=self.author_edit.text(),
                             date_from=self.from_date.date().toPython() if self.from_check.isChecked() else None,
                             date_to=self.to_date.date().toPython() if self.to_check.isChecked() else None,
                             branch_ref=self.branch_combo.currentData())

    def _active_filter_count(self) -> int:
        return sum((bool(self.author_edit.text().strip()), self.from_check.isChecked(),
                    self.to_check.isChecked(), self.branch_combo.currentData() is not None))

    def _clear_fields(self):
        self.query_edit.clear()
        self.author_edit.clear()
        self.from_check.setChecked(False)
        self.to_check.setChecked(False)
        self.from_date.setDate(QDate.currentDate())
        self.to_date.setDate(QDate.currentDate())
        self.branch_combo.setCurrentIndex(0)
        self._query = ""

    def _reset_controls(self):
        self.reset_requested.emit()
        self._loading = self._revealing = False
        self._clear_fields()
        self._reset_results()
        self._set_status(tr(SEARCH_INITIAL_HINT))
        self._update_state()
        self.query_edit.setFocus()

    def invalidate_results(self):
        self._loading = self._revealing = False
        self._reset_results()
        self._set_status(tr('История обновляется: выполните поиск заново.'))
        self._update_state()

    def finish_refresh(self, success: bool):
        if self.status_label.text() != tr('История обновляется: выполните поиск заново.'):
            return
        if success:
            self._set_status(tr('История обновлена: выполните поиск заново.'))
        else:
            self._set_status(tr('Не удалось обновить историю. Повторите обновление и поиск.'), error=True)

    def show_overlay(self) -> None:
        """Открывает окно; последний запрос восстанавливается в поле ввода."""
        if not self.isHidden():
            self.raise_()
            self.query_edit.setFocus()
            return
        self._loading = False
        self._revealing = False
        self._reset_results()
        if self.query_edit.text().strip() or self._active_filter_count():
            self._set_status(
                tr('Запрос восстановлен: нажмите «Найти», чтобы выполнить поиск заново.')
            )
        else:
            self._set_status(tr(SEARCH_INITIAL_HINT))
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
        self._reset_results()
        self._update_state()
        self.hide()

    def reset(self) -> None:
        """Сбрасывает запрос и результаты; вызывается при смене репозитория."""
        self._loading = False
        self._revealing = False
        self._clear_fields()
        self.set_branches(())
        self.filters_button.setChecked(False)
        self._reset_results()
        self._set_status(tr(SEARCH_INITIAL_HINT))
        self._update_state()
        self.hide()

    def set_searching(self, *, advanced: bool = False) -> None:
        """Состояние «поиск»: предыдущая выдача больше не актуальна."""
        self._loading = True
        self._revealing = False
        self._reset_results()
        self._set_status(tr('Поиск коммитов по фильтрам…') if advanced else tr(SEARCH_LOADING_TEXT),
                         phrases=(tr('Ищем коммиты'),tr('Ждём ответ Git')))
        self._update_state()

    def set_loading_more(self, loading: bool) -> None:
        """Блокирует страницу, пока загружается следующая."""
        self._loading = loading
        self._revealing = False
        if loading:
            self._set_status(tr(SEARCH_LOADING_MORE_TEXT),phrases=(tr('Читаем результаты'),tr('Ждём ответ Git')))
        else:
            self.status_label.stop_loading()
        self._update_state()

    def set_revealing(self) -> None:
        """Состояние перехода к коммиту на графе; догрузка истории идёт фоном."""
        self._loading = False
        self._revealing = True
        self._set_status(tr(SEARCH_REVEALING_TEXT),phrases=(tr('Ищем узел в истории'),tr('Читаем данные Git')))
        self._update_state()

    def set_results(
        self,
        commits: Sequence[Commit],
        *,
        query: str,
        has_more: bool,
        append: bool,
        prepared: SearchQuery | None = None,
    ) -> None:
        """Показывает страницу результатов, добавляя её к уже показанным.

        ``append=False`` заменяет выдачу (новый запрос), ``append=True`` дописывает
        следующую страницу к уже отображённым результатам.
        """
        if not append:
            self._reset_results()
        self._query = query
        self._prepared_query = prepared
        dated = prepared is not None and (prepared.since is not None or prepared.until is not None)
        self.results_tree.headerItem().setText(3, tr('Дата коммитера') if dated else tr('Дата'))
        self.active_query_label.setVisible(prepared is not None and prepared.advanced)
        self.active_query_label.setText(advanced_search_summary(prepared) if prepared is not None else "")
        if prepared is not None and prepared.branch_oid:
            self.active_query_label.setToolTip(prepared.branch_oid)
        else:
            self.active_query_label.setToolTip("")
        self._loading = False
        self._revealing = False
        for commit in commits:
            self._append_row(commit, query, prepared)
        self._results = (*self._results, *commits)
        self._has_more = has_more
        if self._results:
            self._set_status(
                search_results_status(len(self._results), has_more=has_more)
            )
        else:
            self._set_status(tr('По заданным фильтрам ничего не найдено.') if prepared is not None and prepared.advanced else search_empty_text(query))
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

    def contains_commit(self, oid: str) -> bool:
        return any(commit.hash == oid for commit in self._results)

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

    def _append_row(self, commit: Commit, query: str, prepared: SearchQuery | None = None) -> None:
        preview = (f"{commit.author_name} <{commit.author_email}>" if prepared is not None and prepared.author and not query
                   else search_match_preview(commit, query))
        dated = prepared is not None and (prepared.since is not None or prepared.until is not None)
        item = QTreeWidgetItem(
            [
                commit.short_hash,
                commit.subject,
                commit.author_name,
                format_commit_date(commit, committer=dated),
                _format_refs(commit.refs),
                preview,
            ]
        )
        item.setFont(0, mono_font(item.font(0)))
        item.setData(0, Qt.ItemDataRole.UserRole, commit.hash)
        item.setToolTip(0, commit.hash)
        item.setToolTip(_SUBJECT_COLUMN, '<pre>' + html.escape(commit.subject) + '</pre>')
        item.setToolTip(2, '<pre>' + html.escape(f'{commit.author_name} <{commit.author_email}>') + '</pre>')
        item.setToolTip(_PREVIEW_COLUMN, '<pre>' + html.escape(preview) + '</pre>')
        self.results_tree.addTopLevelItem(item)

    def _reset_results(self) -> None:
        self.results_tree.clear()
        self._results = ()
        self._prepared_query = None
        self.active_query_label.clear()
        self.active_query_label.hide()
        self.results_tree.headerItem().setText(3, tr('Дата'))
        self._has_more = False

    def _set_status(self, message: str, *, error: bool = False, phrases=()) -> None:
        if phrases and not error:
            self.status_label.start_loading(message,*phrases)
        else:
            self.status_label.setText(message)
        toned_style(self.status_label,
            f"color: {_ERROR_COLOR if error else _INFO_COLOR};"
        )

    def _update_state(self) -> None:
        idle = not self._loading and not self._revealing
        # A new query can replace a pending/busy one, while page and reveal
        # actions stay disabled until a validated result arrives.
        editable = not self._revealing
        self.query_edit.setEnabled(editable)
        self.search_button.setEnabled(editable)
        self.filters_button.setEnabled(editable)
        self.author_edit.setEnabled(editable)
        self.branch_combo.setEnabled(editable)
        self.from_check.setEnabled(editable)
        self.to_check.setEnabled(editable)
        self.from_date.setEnabled(editable and self.from_check.isChecked())
        self.to_date.setEnabled(editable and self.to_check.isChecked())
        count = self._active_filter_count()
        self.filters_button.setText(tr('Фильтры ({0})', count) if count else tr('Фильтры'))
        dated = (self.from_check.isChecked() or self.to_check.isChecked()
                 or (self._prepared_query is not None and (self._prepared_query.since is not None or self._prepared_query.until is not None)))
        self.date_warning.setVisible(dated)
        selected = self.selected_commit_hash
        self.show_on_graph_button.setEnabled(selected is not None and idle)
        self.show_on_graph_button.setToolTip(
            tr('Открыть выбранный коммит на графе.')
            if selected is not None
            else tr('Выберите результат в списке.')
        )
        # Кнопка есть только при продолжении: следующих страниц может не быть.
        self.load_more_button.setVisible(self._has_more)
        self.load_more_button.setEnabled(self._has_more and idle)

    def _submit(self) -> None:
        if not self.search_button.isEnabled():
            return
        if self._active_filter_count():
            self.advanced_search_requested.emit(self.filters())
        else:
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
        self.close_requested.emit()

    def eventFilter(self, watched, event):  # noqa: N802 (Qt API)
        if event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._close()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                for edit in (self.from_date, self.to_date):
                    if watched is edit or watched is edit.lineEdit():
                        edit.interpretText()
                        self._submit()
                        return True
        return super().eventFilter(watched, event)

    def _fit_parent(self) -> None:
        fit_overlay(self, self.card, preferred_width=_CARD_WIDTH,
                    preferred_min_height=_CARD_MIN_HEIGHT)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._fit_parent()
        super().showEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.key() == Qt.Key.Key_Escape:
            self._close()
            event.accept()
            return
        super().keyPressEvent(event)
