"""Правая панель: детали коммита и список изменённых файлов.

Виджет не запускает Git: данные (``Commit``, ``FileChange``) передаёт
Presentation после фоновой загрузки. Diff здесь не показывается — выбранный файл
открывается в большой панели поверх окна (``DiffOverlay``), поэтому маленького
внутреннего diff и его splitter'а нет: панель целиком занята данными коммита и
списком файлов.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel

import html
from collections.abc import Sequence
from datetime import datetime

from git_visualizer.presentation.widgets.action_menu import ActionMenu, command_icon
from git_visualizer.presentation.typography import mono_span
from PySide6.QtCore import QEvent, QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QHeaderView, QHBoxLayout, QAbstractItemView,
    QLabel,
    QMenu,
    QPushButton,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models.snapshot import display_git_name, snapshot_change_path
from git_visualizer.domain.models import Commit, FileChange

_FILE_CHANGE_LABELS: dict[FileChangeType, str] = {
    FileChangeType.ADDED: "добавлен",
    FileChangeType.MODIFIED: "изменён",
    FileChangeType.DELETED: "удалён",
    FileChangeType.RENAMED: "переименован",
    FileChangeType.COPIED: "скопирован",
    FileChangeType.TYPE_CHANGED: "тип изменён",
}

_PLACEHOLDER_TEXT = "Коммит не выбран"
_EMPTY_REPOSITORY_TEXT = "В репозитории пока нет коммитов."
_FILES_NOT_LOADED_TEXT = "Файлы не загружены"


class CommitDetailsPanel(QWidget):
    """Сведения о коммите и изменённые файлы; выбор файла сообщается сигналом."""

    close_requested = Signal()
    expansion_changed = Signal()
    file_selected = Signal(object)  # FileChange
    search_commits_requested = Signal()  # открыть окно поиска коммитов
    file_history_requested = Signal(object)  # FileChange: история одного файла
    snapshot_file_requested = Signal(str, object)  # pinned commit, exact FileChange

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("commit_drawer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.expanded = False

        self._current_commit: Commit | None = None
        self._files: tuple[FileChange, ...] = ()
        self._selected_file: FileChange | None = None
        self._placeholder_text = tr(_PLACEHOLDER_TEXT)
        # ПКМ меняет текущую строку QTreeWidget и иначе открыла бы diff ещё до
        # меню. Флаг подавляет выбор файла на время правого клика, а после меню
        # текущая строка возвращается: контекстное меню не меняет выбор.
        self._context_menu_active = False
        self._context_menu_previous: QTreeWidgetItem | None = None
        self._has_context_menu_previous = False

        title = QLabel(tr('Коммит'))
        title.setObjectName("commit_details_title")
        title.setProperty("typographyRole", "heading")
        title.setStyleSheet("font-weight: 600;")

        # Поиск коммитов — в правой панели, в её верхней части. Панель только
        # сообщает запрос: окно поиска и Git-чтение выполняет MainWindow.
        self.search_button = QPushButton(tr('Поиск коммитов'), self)
        self.search_button.setObjectName("commit_details_search_button")
        self.search_button.setToolTip(
            tr('Найти коммиты по тексту сообщения (subject и body) во всей доступной истории: ветки, remote-tracking ветки, теги и HEAD.')
        )
        self.search_button.clicked.connect(self._request_search)
        self.search_button.setEnabled(False)

        self.metadata_view = QTextBrowser(self)
        self.metadata_view.setObjectName("commit_metadata")
        self.metadata_view.setOpenExternalLinks(False)
        self.metadata_view.setFrameShape(QTextBrowser.Shape.NoFrame)
        self.metadata_view.setMinimumHeight(120)

        files_title = QLabel(tr('Изменённые файлы'))
        files_title.setObjectName("commit_files_title")
        files_title.setProperty("typographyRole", "heading")
        files_title.setStyleSheet("font-weight: 600;")

        self.files_status_label = ShimmerLabel(tr(_FILES_NOT_LOADED_TEXT))
        self.files_status_label.setObjectName("commit_files_status")
        toned_style(self.files_status_label, "color: #64748b;")
        self.files_status_label.setWordWrap(True)

        self.files_tree = QTreeWidget(self)
        self.files_tree.setObjectName("commit_files_tree")
        self.files_tree.setHeaderLabels([tr('Файл'), tr('Статус')])
        self.files_tree.setRootIsDecorated(False)
        self.files_tree.setUniformRowHeights(True)
        self.files_tree.setAlternatingRowColors(False)
        self.files_tree.setMouseTracking(True)
        self.files_tree.viewport().setMouseTracking(True)
        self.files_tree.setFrameShape(QTreeWidget.Shape.NoFrame)
        self.files_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.files_tree.setMinimumHeight(80)
        header = self.files_tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.files_tree.currentItemChanged.connect(self._on_current_item_changed)
        # История файла — действие контекстного меню списка (FR-HIST-10).
        # Меню не меняет компоновку: панель только сообщает выбранный файл.
        self.files_tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.files_tree.customContextMenuRequested.connect(self._show_files_menu)
        self.files_tree.viewport().installEventFilter(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        heading = QHBoxLayout()
        heading.addWidget(title,1)
        close = QPushButton("×",self)
        close.setObjectName("commit_card_close")
        close.setAccessibleName(tr('Скрыть карточку коммита'))
        close.setToolTip(tr('Скрыть карточку коммита'))
        close.setFixedWidth(28)
        close.clicked.connect(self.close_requested)
        heading.addWidget(close)
        layout.addLayout(heading)
        self.subject = QLabel(self)
        self.subject.setTextFormat(Qt.TextFormat.PlainText)
        self.subject.setWordWrap(True)
        self.subject.setProperty("typographyRole", "heading")
        self.subject.setStyleSheet("font-weight:600;")
        self.summary = QLabel(self)
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.subject)
        summary_row = QHBoxLayout()
        summary_row.setSpacing(4)
        summary_row.addWidget(self.summary,1)
        self.copy_sha_button = QToolButton(self)
        self.copy_sha_button.setObjectName("commit_copy_sha")
        self.copy_sha_button.setAccessibleName(tr('Копировать SHA'))
        self.copy_sha_button.setToolTip(tr('Копировать короткий или полный SHA коммита'))
        self.copy_sha_button.setFixedSize(30,26)
        self.copy_sha_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.copy_sha_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.copy_sha_button.setIcon(command_icon("copy"))
        copy_menu = ActionMenu(self.copy_sha_button)
        self._copy_short = copy_menu.command(tr('Копировать короткий SHA'), lambda: self._copy_hash(True), glyph="copy")
        self._copy_full = copy_menu.command(tr('Копировать полный SHA'), lambda: self._copy_hash(False), glyph="copy")
        self._copy_short.setObjectName("copy_short_sha_action")
        self._copy_full.setObjectName("copy_full_sha_action")
        self._copy_source = None
        copy_menu.aboutToShow.connect(self._prepare_copy)
        self.copy_sha_button.setMenu(copy_menu)
        self.copy_sha_button.setEnabled(False)
        summary_row.addWidget(self.copy_sha_button)
        layout.addLayout(summary_row)
        layout.addWidget(self.files_status_label)
        self.details_button = QPushButton(tr('Детали коммита'),self)
        self.details_button.setCheckable(True)
        self.details_button.toggled.connect(self.set_expanded)
        self.diff_button = QPushButton(tr('Открыть diff'), self)
        self.diff_button.clicked.connect(self._open_selected_diff)
        layout.addSpacing(4)
        layout.addWidget(self.details_button)
        layout.addWidget(self.diff_button)
        layout.addWidget(self.metadata_view,1)
        layout.addWidget(files_title)
        layout.addWidget(self.files_tree,2)
        self._expanded_widgets = (self.metadata_view, files_title, self.files_tree)
        self.set_expanded(False)

        self.clear()

    # --- публичный интерфейс ---

    def set_expanded(self, value):
        self.expanded = bool(value)
        for widget in self._expanded_widgets:
            widget.setVisible(self.expanded)
        self.expansion_changed.emit()

    def _open_selected_diff(self):
        if self._files:
            self._request_file_diff(self._selected_file or self._files[0])

    def show_commit(self, commit: Commit) -> None:
        """Показывает данные коммита и начинает состояние загрузки файлов."""
        self._current_commit = commit
        self.copy_sha_button.setEnabled(True)
        self.subject.setText(self.subject.fontMetrics().elidedText(commit.subject, Qt.TextElideMode.ElideRight, 420))
        self.subject.setToolTip("<p>" + html.escape(commit.subject) + "</p>")
        self.summary.setText(f"{mono_span(commit.short_hash)} &nbsp;·&nbsp; {html.escape(commit.author_name)}")
        self._placeholder_text = ""
        self.metadata_view.setHtml(_metadata_html(commit))
        self.set_files_loading()

    def refresh_appearance(self):
        self.copy_sha_button.setIcon(command_icon("copy"))

    def _prepare_copy(self):
        self._copy_source = self._current_commit
        for action in (self._copy_short,self._copy_full):
            action.setEnabled(self._copy_source is not None)

    def _copy_hash(self,short):
        # Pin the displayed commit when opening the menu. A refresh or a
        # selection change cannot silently copy the hash of another commit.
        commit = self._copy_source
        if commit is not None and commit == self._current_commit:
            QApplication.clipboard().setText(commit.short_hash if short else commit.hash)

    def set_files_loading(self) -> None:
        self._files = ()
        self.diff_button.setEnabled(False)
        self._selected_file = None
        self._replace_files_placeholder(tr('Загрузка файлов…'))
        self.files_status_label.start_loading(tr('Загрузка файлов…'),tr('Читаем файлы коммита'),tr('Ждём ответ Git'))

    def set_files(self, files: Sequence[FileChange]) -> None:
        """Заполняет список файлов; выбор файла сообщается сигналом."""
        self._files = tuple(files)
        self.diff_button.setEnabled(bool(self._files))
        self._selected_file = None
        self._replace_files_placeholder(None)

        self.files_tree.blockSignals(True)
        for index, file_change in enumerate(self._files):
            item = QTreeWidgetItem(
                [_file_display_path(file_change), _change_label(file_change)]
            )
            item.setToolTip(0, "<span>"+html.escape(_file_display_path(file_change))+"</span>")
            item.setData(0, Qt.ItemDataRole.UserRole, index)
            self.files_tree.addTopLevelItem(item)
        self.files_tree.blockSignals(False)

        if self._files:
            self.files_status_label.setText(tr('Файлов: {0}', len(self._files)))
        else:
            self.files_status_label.setText(tr('В коммите нет изменённых файлов.'))

    def set_files_error(self, message: str) -> None:
        self._files = ()
        self.diff_button.setEnabled(False)
        self._selected_file = None
        self._replace_files_placeholder(message)
        self.files_status_label.setText(message)

    def clear_file_selection(self) -> None:
        """Снимает выбор файла, чтобы его можно было открыть снова."""
        self.files_tree.blockSignals(True)
        self.files_tree.clearSelection()
        self.files_tree.setCurrentItem(None)
        self.files_tree.blockSignals(False)
        self._selected_file = None

    def show_empty_repository(self) -> None:
        """Пустое состояние для репозитория без коммитов."""
        self._current_commit = None
        self._copy_source = None
        self.copy_sha_button.setEnabled(False)
        self._files = ()
        self.diff_button.setEnabled(False)
        self._selected_file = None
        self._placeholder_text = tr(_EMPTY_REPOSITORY_TEXT)
        self.metadata_view.setHtml(
            f"<p style='color: #64748b;'>{html.escape(tr(_EMPTY_REPOSITORY_TEXT))}</p>"
        )
        self._replace_files_placeholder(tr('Нет коммитов'))
        self.files_status_label.setText(tr('Нет коммитов'))

    def clear(self) -> None:
        """Сбрасывает панель: коммит не выбран."""
        self._current_commit = None
        self._copy_source = None
        self.copy_sha_button.setEnabled(False)
        self._files = ()
        self.diff_button.setEnabled(False)
        self._selected_file = None
        self._placeholder_text = tr(_PLACEHOLDER_TEXT)
        self.metadata_view.setHtml(
            f"<p style='color: #64748b;'>{html.escape(tr(_PLACEHOLDER_TEXT))}</p>"
        )
        self._replace_files_placeholder(tr(_FILES_NOT_LOADED_TEXT))
        self.files_status_label.setText(tr(_FILES_NOT_LOADED_TEXT))

    def build_files_menu(self, file_change: FileChange | None) -> QMenu:
        """Создаёт контекстное меню списка файлов коммита (FR-HIST-10).

        Пункты «Diff» и «История файла» доступны только для строки реального
        файла: плейсхолдеры «Загрузка файлов…» и пустые состояния действию не
        подлежат. «Diff» открывает diff тем же сигналом, что и левый клик по
        строке; меню только сообщает выбор, Git-чтение запускает MainWindow.
        """
        menu = ActionMenu(self)
        diff_action = menu.command("Diff", glyph="diff")
        diff_action.setObjectName("commit_file_diff_action")
        diff_action.setEnabled(file_change is not None)
        history_action = menu.command(tr('История файла'), glyph="history")
        history_action.setObjectName("commit_file_history_action")
        history_action.setEnabled(file_change is not None)
        snapshot_action = menu.command(tr('Открыть файл в коммите'), glyph="file")
        snapshot_action.setObjectName("commit_snapshot_file_action")
        menu.setToolTipsVisible(True)
        source = self._current_commit
        reason = tr('Выберите файл коммита.')
        if file_change is not None and source is not None:
            try:
                snapshot_change_path(file_change)
            except ValueError as error:
                reason = str(error)
            else:
                reason = "" if any(row is file_change for row in self._files) else tr('Файл больше не выбран.')
        snapshot_action.setEnabled(not reason)
        snapshot_action.setToolTip(reason or tr('Показать содержимое файла в выбранном снимке.'))
        if not reason:
            def request_snapshot(_checked=False, commit=source, change=file_change):
                if self._current_commit == commit and any(row is change for row in self._files):
                    self.snapshot_file_requested.emit(commit.hash, change)
            snapshot_action.triggered.connect(request_snapshot)
        if file_change is None:
            for action in (diff_action, history_action):
                action.setToolTip(
                    tr('Выберите файл коммита: действия относятся к одному файлу.')
                )
        else:
            diff_action.setToolTip(tr('Открыть diff файла в выбранном коммите.'))

            def request_diff(
                _checked: bool = False, change: FileChange = file_change
            ) -> None:
                self._request_file_diff(change)

            diff_action.triggered.connect(request_diff)
            history_action.setToolTip(
                tr('Показать коммиты, изменявшие этот файл, от выбранного коммита по его ancestry.')
            )

            def request_history(
                _checked: bool = False, change: FileChange = file_change
            ) -> None:
                self.file_history_requested.emit(change)

            history_action.triggered.connect(request_history)
        return menu

    def set_search_enabled(self, enabled: bool) -> None:
        """Разрешает поиск, когда открыт репозиторий с загруженной историей.

        Поиск ничего не меняет в Git, поэтому занятость операцией его не
        блокирует: кнопка доступна всегда, пока открыт репозиторий.
        """
        self.search_button.setEnabled(enabled)
        self.search_button.setToolTip(
            tr('Найти коммиты по тексту сообщения (subject и body) во всей доступной истории: ветки, remote-tracking ветки, теги и HEAD.')
            if enabled
            else tr('Репозиторий ещё не загружен.')
        )

    @property
    def current_commit(self) -> Commit | None:
        return self._current_commit

    @property
    def selected_file(self) -> FileChange | None:
        return self._selected_file

    @property
    def files(self) -> tuple[FileChange, ...]:
        return self._files

    @property
    def placeholder_text(self) -> str:
        return self._placeholder_text

    # --- внутренняя реализация ---

    def _request_file_diff(self, file_change: FileChange) -> None:
        """Открывает diff файла из контекстного меню, выбирая его строку.

        Используется тот же сигнал `file_selected`, что и при левом клике:
        MainWindow не различает источник запроса. Текущая строка ставится на
        выбранный файл, а сигнал испускается один раз — без `currentItemChanged`.
        """
        self._select_file_row(file_change)
        self._selected_file = file_change
        self.file_selected.emit(file_change)

    def _select_file_row(self, file_change: FileChange) -> None:
        """Делает строку файла текущей, не порождая выбор файла повторно."""
        index = next(
            (
                number
                for number, change in enumerate(self._files)
                if change is file_change
            ),
            None,
        )
        if index is None:
            try:
                index = self._files.index(file_change)
            except ValueError:
                return
        item = self.files_tree.topLevelItem(index)
        if item is None:
            return
        # Меню больше не должно восстанавливать прежнюю строку: пользователь
        # явно выбрал действие для этого файла.
        self._context_menu_active = False
        self._has_context_menu_previous = False
        self._context_menu_previous = None
        self.files_tree.blockSignals(True)
        try:
            self.files_tree.setCurrentItem(item)
        finally:
            self.files_tree.blockSignals(False)

    def _request_search(self, _checked: bool = False) -> None:
        """Сообщает запрос поиска; окно и Git-чтение выполняет MainWindow."""
        if not self.search_button.isEnabled():
            return
        self.search_commits_requested.emit()

    def _replace_files_placeholder(self, text: str | None) -> None:
        self.files_tree.blockSignals(True)
        self.files_tree.clear()
        if text:
            item = QTreeWidgetItem([text, ""])
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.files_tree.addTopLevelItem(item)
        self.files_tree.blockSignals(False)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt API)
        """Запоминает состояние до правого клика и снимает выбор после меню."""
        if watched is self.files_tree.viewport():
            event_type = event.type()
            if (
                event_type == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.RightButton
            ):
                # Пока QTreeWidget обрабатывает это нажатие и делает строку
                # текущей, diff открывать нельзя: пользователь вызвал меню.
                self._context_menu_previous = self.files_tree.currentItem()
                self._has_context_menu_previous = True
                self._context_menu_active = True
            elif (
                event_type == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._context_menu_active = False
                self._has_context_menu_previous = False
                self._context_menu_previous = None
        return super().eventFilter(watched, event)

    def _show_files_menu(self, position: QPoint) -> None:
        """Открывает контекстное меню для строки файла под курсором."""
        file_change: FileChange | None = None
        item = self.files_tree.itemAt(position)
        if item is not None:
            index = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(index, int) and 0 <= index < len(self._files):
                file_change = self._files[index]
        menu = self.build_files_menu(file_change)
        try:
            menu.exec(self.files_tree.viewport().mapToGlobal(position))
        finally:
            menu.deleteLater()
            self._restore_current_after_context_menu()

    def _restore_current_after_context_menu(self) -> None:
        """Возвращает текущую строку, изменённую правым кликом, без сигнала."""
        if not self._has_context_menu_previous:
            self._context_menu_active = False
            return
        previous = self._context_menu_previous
        self._context_menu_previous = None
        self._has_context_menu_previous = False
        self._context_menu_active = False
        if previous is self.files_tree.currentItem():
            return
        self.files_tree.blockSignals(True)
        try:
            self.files_tree.setCurrentItem(previous)
        finally:
            self.files_tree.blockSignals(False)

    def _on_current_item_changed(
        self, current: QTreeWidgetItem | None, previous: QTreeWidgetItem | None
    ) -> None:
        # Правый клик меняет текущую строку только для контекстного меню: diff
        # открывается левым кликом или клавиатурой, а меню — отдельное действие.
        if self._context_menu_active:
            return
        if current is None:
            return
        index = current.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(index, int) or not 0 <= index < len(self._files):
            return
        self._selected_file = self._files[index]
        self.file_selected.emit(self._selected_file)


def _metadata_html(commit: Commit) -> str:
    refs = _format_refs(commit.refs)
    message = html.escape(_full_message(commit)).replace("\n", "<br>")
    comparison = html.escape(_comparison_note(commit))
    return (
        tr('<p>{0}</p><p>{1}</p><p>{2}</p><p><b>Короткий hash:</b> {3}<br><b>Полный hash:</b> {4}</p><p><b>Автор:</b> {5} &lt;{6}&gt;<br><b>Дата автора:</b> {7}<br><b>Committer:</b> {8} &lt;{9}&gt;<br><b>Дата коммита:</b> {10}<br><b>Refs:</b> {11}</p>', mono_span(tr('Сообщение')), message, comparison, mono_span(commit.short_hash), mono_span(commit.hash), html.escape(commit.author_name), html.escape(commit.author_email), html.escape(_format_datetime(commit.authored_at)), html.escape(commit.committer_name), html.escape(commit.committer_email), html.escape(_format_datetime(commit.committed_at)), html.escape(refs))
    )


def _comparison_note(commit: Commit) -> str:
    if commit.is_root:
        return tr('Корневой коммит — изменения относительно пустого дерева.')
    parent = commit.parent_hashes[0][:7]
    if commit.is_merge:
        return tr('Merge-коммит — изменения относительно первого родителя {0}.', parent)
    return tr('Изменения относительно родителя {0}.', parent)


def _format_refs(refs: Sequence[str]) -> str:
    if not refs:
        return "—"
    result: list[str] = []
    for ref in refs:
        if ref == "HEAD":
            result.append("HEAD")
        elif ref.startswith("refs/heads/"):
            result.append(ref.removeprefix("refs/heads/"))
        elif ref.startswith("refs/remotes/"):
            result.append(ref.removeprefix("refs/remotes/"))
        elif ref.startswith("refs/tags/"):
            result.append(f"{ref.removeprefix('refs/tags/')} (tag)")
        else:
            result.append(ref)
    return ", ".join(result)


def _file_display_path(file_change: FileChange) -> str:
    path = (display_git_name(file_change.raw_path) if file_change.raw_path is not None
            else file_change.path)
    if file_change.old_path:
        old = (display_git_name(file_change.raw_old_path) if file_change.raw_old_path is not None
               else file_change.old_path)
        return f"{old} → {path}"
    return path


def _change_label(file_change: FileChange) -> str:
    return tr(_FILE_CHANGE_LABELS.get(file_change.change_type, file_change.change_type.value))


def _full_message(commit: Commit) -> str:
    if commit.body:
        return f"{commit.subject}\n\n{commit.body}"
    return commit.subject


def _format_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        return value.strftime("%d.%m.%Y %H:%M:%S")
    return value.strftime("%d.%m.%Y %H:%M:%S %z")
