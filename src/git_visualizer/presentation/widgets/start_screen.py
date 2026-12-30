"""Стартовый экран: открытие репозитория и состояние окружения Git."""

from __future__ import annotations

from git_visualizer.presentation.theme import colors, toned_style

from collections.abc import Sequence
from pathlib import PureWindowsPath

from PySide6.QtCore import Qt, Signal, QSignalBlocker, QPointF
from PySide6.QtGui import QAction, QKeySequence, QColor, QBrush, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout, QTabWidget,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from git_visualizer import __version__
from git_visualizer.application.services.git_environment_service import GitEnvironment
from git_visualizer.domain.models.favorite_repository import FavoriteRepository
from git_visualizer.presentation.error_texts import GIT_INSTALL_URL

_NEUTRAL_COLOR = "#475569"
_SUCCESS_COLOR = "#15803d"
_WARNING_COLOR = "#b45309"
_ERROR_COLOR = "#b91c1c"

# Ширина карточки и её внутренней области (карточка фиксирована, чтобы подписи
# не пересчитывали высоту через heightForWidth, что приводило к обрезке текста).
_CARD_WIDTH = 680
_CARD_PADDING = 32
_CARD_BORDER = 1  # рамка QFrame.Shape.StyledPanel
_CONTENT_WIDTH = _CARD_WIDTH - 2 * (_CARD_PADDING + _CARD_BORDER)
_MIN_STATUS_HEIGHT = 12
# Список недавних показывается не выше этого числа строк; дальше — прокрутка.
_MAX_RECENT_VISIBLE_ROWS = 5


class _RepositoryNameDelegate(QStyledItemDelegate):
    """Measure height normally but fit even a very long name to the viewport."""
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setWidth(1)  # QListView stretches a list-mode row to the available width.
        return size


def _repository_label(path: str) -> str:
    # Both separators are accepted by the Windows application; no disk access.
    name = PureWindowsPath(path).name or path
    return "".join(char if char.isprintable() else "�" for char in name)


class _LastProjectCard(QPushButton):
    """Decorative branch mark on the start card only; never presented as repository data."""

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.width() < 535:
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = QColor(colors()["accent"])
            painter.setPen(QPen(color, 2))
            x, y = self.width() - 166, self.height() * 0.63
            points = [QPointF(x,y), QPointF(x+33,y), QPointF(x+54,y-22),
                      QPointF(x+96,y-22), QPointF(x+110,y), QPointF(x+146,y)]
            for a,b in ((0,1),(1,2),(2,3),(1,4),(4,5)):
                painter.drawLine(points[a],points[b])
            painter.setBrush(color)
            for point in points:
                painter.drawEllipse(point,3,3)
        finally:
            painter.end()


class StartScreen(QWidget):
    """Экран до открытия репозитория.

    Показывает кнопку выбора папки, краткую подсказку, список недавних
    репозиториев и результат проверки Git. Папку выбирает MainWindow
    (стандартный диалог), экран только сообщает о запросе. Недавние репозитории
    приходят готовым списком (уже упорядоченным и ограниченным по длине) из
    ``AppSettings``; экран ничего не сохраняет.
    """

    open_repository_requested = Signal()
    create_repository_requested = Signal()
    clone_repository_requested = Signal()
    recent_repository_requested = Signal(str)
    recent_remove_requested = Signal(str)
    favorite_repository_requested = Signal(object)
    favorite_remove_requested = Signal(object)
    settings_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("start_screen")

        card = QFrame(self)
        card.setObjectName("start_screen_card")
        card.setMaximumWidth(860)
        card.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        card.setFrameShape(QFrame.Shape.StyledPanel)
        self._card = card

        title = QLabel("Репозитории")
        title.setObjectName("start_screen_title")
        title.setAlignment(Qt.AlignmentFlag.AlignLeft)
        title.setStyleSheet("font-size: 28px; font-weight: 600;")

        subtitle = QLabel("Просмотр истории Git-репозитория и графа коммитов")
        subtitle.setObjectName("start_screen_subtitle")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        subtitle.setWordWrap(False)
        toned_style(subtitle, "color: #475569;")

        self.open_button = QPushButton("Открыть репозиторий")
        self.open_button.setObjectName("open_repository_button")
        self.open_button.setMinimumHeight(40)
        self.open_button.clicked.connect(self.open_repository_requested)

        self.create_button = QPushButton("Создать репозиторий")
        self.create_button.setObjectName("create_repository_button")
        self.create_button.setMinimumHeight(40)
        self.create_button.setToolTip(
            "Создать обычный Git-репозиторий без первого коммита в выбранной папке"
        )
        self.create_button.clicked.connect(self.create_repository_requested)

        self.clone_button = QPushButton("Клонировать репозиторий")
        self.clone_button.setObjectName("clone_repository_button")
        self.clone_button.setMinimumHeight(40)
        self.clone_button.clicked.connect(self.clone_repository_requested)

        self.settings_button = QPushButton("Настройки…")
        self.settings_button.setObjectName("settings_button")
        self.settings_button.setMinimumHeight(40)
        self.settings_button.setToolTip("Лимит загрузки коммитов и другие настройки")
        self.settings_button.clicked.connect(self.settings_requested)

        hint = QLabel(
            "Выберите папку проекта с Git-репозиторием.\n"
            "При открытии можно выбрать вложенную папку.\n"
            "Приложение само найдёт корень."
        )
        hint.setObjectName("start_screen_hint")
        hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        hint.setWordWrap(False)
        toned_style(hint, "color: #64748b;")

        self.recent_section = self._make_recent_section(card)
        self.favorite_section = self._make_favorite_section(card)

        self.git_status_label = QLabel("Проверка Git…")
        self.git_status_label.setObjectName("git_status_label")
        self.git_status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.git_status_label.setWordWrap(True)
        self.git_status_label.setMinimumWidth(0)
        self.git_status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum
        )
        toned_style(self.git_status_label, f"color: {_NEUTRAL_COLOR};")

        self.version_label = QLabel(f"Версия {__version__}", card)
        self.version_label.setObjectName("start_screen_version")
        self.version_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.version_label.setToolTip("Версия приложения Git Visualizer")
        toned_style(self.version_label, "color: #64748b; font-size: 12px;")

        top = QHBoxLayout()
        top.addWidget(title,1)
        top.addWidget(self.settings_button)
        self.last_project = _LastProjectCard(card)
        self.last_project.setObjectName("last_project")
        self.last_project.setAccessibleName("Продолжить последний проект")
        self.last_project.setMinimumHeight(78)
        self.last_project.hide()
        self.last_project.clicked.connect(self._resume_project)
        self._last_path = None

        buttons = QHBoxLayout()
        for button, caption in ((self.open_button,"Открыть папку…"), (self.clone_button,"Клонировать…"),
                                (self.create_button,"Создать…")):
            button.setText(caption)
            buttons.addWidget(button)
        subtitle.setText("Откройте репозиторий")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignLeft)
        subtitle.setStyleSheet("font-weight:600;")
        self._empty_title = subtitle
        self.lists = QTabWidget(card)
        self.lists.addTab(self.recent_section,"Недавние")
        self.lists.addTab(self.favorite_section,"Избранные")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22,18,22,18)
        card_layout.setSpacing(10)
        card_layout.addLayout(top)
        card_layout.addWidget(self.last_project)
        card_layout.addWidget(subtitle)
        card_layout.addLayout(buttons)
        card_layout.addWidget(self.lists)
        card_layout.addWidget(self.git_status_label)
        card_layout.addWidget(self.version_label)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16,12,16,12)
        outer.addStretch(1)
        center = QHBoxLayout()
        center.addStretch(1)
        center.addWidget(card,16)
        center.addStretch(1)
        outer.addLayout(center)
        outer.addStretch(1)

        self._update_status_height()

    def _resume_project(self):
        if self._last_path and self.open_button.isEnabled():
            self.recent_repository_requested.emit(self._last_path)

    def set_open_enabled(self, enabled: bool) -> None:
        """Блокирует открытие и создание репозитория на время операции."""
        self.open_button.setEnabled(enabled)
        self.last_project.setEnabled(enabled)
        self.create_button.setEnabled(enabled)
        self.clone_button.setEnabled(enabled)
        # Global settings do not depend on repository/Git readiness.
        # Пока репозиторий открывается, повторный выбор из списка не нужен.
        self.recent_list.setEnabled(enabled)
        self.favorite_list.setEnabled(enabled)
        self._update_recent_actions()
        self._update_favorite_actions()

    def set_recent_repositories(self, paths: Sequence[str]) -> None:
        """Показывает недавние репозитории; пустой список скрывает блок.

        Экран только отображает переданный список и сообщает о выборе сигналом
        ``recent_repository_requested``. Существование пути проверяет MainWindow
        перед открытием: перемещённый репозиторий не должен ломать старт.
        """
        items = [path for path in paths if path.strip()]
        self._last_path = items[0] if items else None
        self.last_project.setVisible(bool(items))
        self._empty_title.setVisible(not items)
        if self._last_path:
            name = _repository_label(self._last_path)
            shown = self.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 310)
            self.last_project.setText(f"Последний проект\n{shown.replace('&','&&')}    →")
            self.last_project.setToolTip(self._last_path)
        previous = self.recent_list.currentItem()
        selected = previous.data(Qt.ItemDataRole.UserRole) if previous is not None else None
        self.recent_list.clear()
        for path in items:
            item = QListWidgetItem(_repository_label(path))
            item.setToolTip(f"Открыть репозиторий: {path}")
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.recent_list.addItem(item)
            if path == selected:
                self.recent_list.setCurrentItem(item)
        if items and self.recent_list.currentItem() is None:
            self.recent_list.setCurrentRow(0)
        self._update_recent_actions()
        if not items:
            self.lists.setTabEnabled(0,False)
        else:
            self._update_recent_list_height(len(items))
            self.lists.setTabEnabled(0,True)
        self._update_status_height()

    @property
    def recent_repositories(self) -> tuple[str, ...]:
        """Пути недавних репозиториев в порядке показа."""
        return tuple(
            self.recent_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.recent_list.count())
        )

    def _make_recent_section(self, parent: QWidget) -> QWidget:
        """Блок «Недавние репозитории»: заголовок, список и подсказка."""
        section = QWidget(parent)
        section.setObjectName("recent_section")

        title = QLabel("Недавние репозитории", section)
        title.setObjectName("recent_title")
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        title.setStyleSheet("font-weight: 600;")

        self.recent_list = QListWidget(section)
        self.recent_list.setItemDelegate(_RepositoryNameDelegate(self.recent_list))
        self.recent_list.setObjectName("recent_repositories_list")
        self.recent_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.recent_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.recent_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.recent_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent_list.setAlternatingRowColors(True)
        self.recent_list.itemActivated.connect(self._on_recent_item_activated)
        self.recent_remove_button = QPushButton('Убрать из недавних', section)
        self.recent_remove_button.setObjectName('recent_remove_button')
        self.recent_remove_button.setToolTip('Убрать выбранную запись из недавних (Delete); файлы не удаляются')
        self.recent_remove_button.setEnabled(False)
        self.recent_remove_button.clicked.connect(self._remove_recent)
        self.recent_remove_action = self._delete_action(self.recent_list, self._remove_recent)
        self.recent_list.currentItemChanged.connect(lambda *_: self._update_recent_actions())

        hint = QLabel("Двойной щелчок открывает репозиторий", section)
        hint.setObjectName("recent_hint")
        hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        toned_style(hint, "color: #64748b;")

        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(title)
        layout.addWidget(self.recent_list)
        layout.addWidget(self.recent_remove_button)
        layout.addWidget(hint)
        section.hide()
        return section

    def _update_recent_list_height(self, count: int) -> None:
        """Высота списка по числу строк; при большом списке появляется прокрутка."""
        rows = min(count, _MAX_RECENT_VISIBLE_ROWS)
        row_height = self.recent_list.sizeHintForRow(0)
        if row_height <= 0:
            row_height = self.recent_list.fontMetrics().height() + 8
        frame = self.recent_list.frameWidth() * 2
        self.recent_list.setFixedHeight(rows * row_height + frame + 4)

    def _on_recent_item_activated(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(path, str) and path.strip():
            self.recent_repository_requested.emit(path)

    @staticmethod
    def _delete_action(widget, callback):
        action = QAction('Убрать запись из списка', widget)
        action.setShortcut(QKeySequence(Qt.Key.Key_Delete))
        action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        action.setAutoRepeat(False)
        action.triggered.connect(callback)
        action.setEnabled(False)
        widget.addAction(action)
        return action

    def _update_recent_actions(self):
        ready = self.recent_list.isEnabled() and self.recent_list.currentItem() is not None
        self.recent_remove_button.setEnabled(ready)
        self.recent_remove_action.setEnabled(ready)

    def _remove_recent(self):
        item = self.recent_list.currentItem()
        if self.recent_list.isEnabled() and item is not None:
            path = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(path, str):
                self.recent_remove_requested.emit(path)

    def _make_favorite_section(self, parent):
        section = QWidget(parent)
        section.setObjectName('favorite_section')
        title = QLabel('Избранные репозитории', section)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        title.setStyleSheet('font-weight: 600;')
        self.favorite_empty = QLabel('Добавьте репозиторий через меню вкладки.', section)
        self.favorite_empty.setObjectName('favorite_empty')
        self.favorite_empty.setWordWrap(True)
        self.favorite_empty.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        toned_style(self.favorite_empty, 'color: #64748b;')
        self.favorite_list = QListWidget(section)
        self.favorite_list.setItemDelegate(_RepositoryNameDelegate(self.favorite_list))
        self.favorite_list.setObjectName('favorite_repositories_list')
        self.favorite_list.setAccessibleName('Избранные репозитории')
        self.favorite_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.favorite_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.favorite_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.favorite_list.setAlternatingRowColors(True)
        self.favorite_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.favorite_list.itemActivated.connect(self._on_favorite_activated)
        self.favorite_list.hide()
        self.favorite_open_button = QPushButton('Открыть', section)
        self.favorite_open_button.setObjectName('favorite_open_button')
        self.favorite_open_button.setToolTip('Проверить и открыть (Enter / двойной щелчок)')
        self.favorite_open_button.clicked.connect(lambda: self._on_favorite_activated(self.favorite_list.currentItem()))
        self.favorite_remove_button = QPushButton('Убрать', section)
        self.favorite_remove_button.setObjectName('favorite_remove_button')
        self.favorite_remove_button.setToolTip('Убрать из избранных (Delete); файлы не удаляются')
        self.favorite_remove_button.clicked.connect(self._remove_favorite)
        self.favorite_remove_action = self._delete_action(self.favorite_list, self._remove_favorite)
        self.favorite_list.currentItemChanged.connect(lambda *_: self._update_favorite_actions())
        row = QHBoxLayout()
        row.addWidget(self.favorite_open_button)
        row.addWidget(self.favorite_remove_button)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(6)
        layout.addWidget(title)
        layout.addWidget(self.favorite_empty)
        layout.addWidget(self.favorite_list)
        layout.addLayout(row)
        layout.addStretch(1)
        self._update_favorite_actions()
        return section

    def set_favorite_repositories(self, entries: Sequence[FavoriteRepository], unavailable=None):
        unavailable = unavailable or {}
        current = self.favorite_list.currentItem()
        selected = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        with QSignalBlocker(self.favorite_list):
            self.favorite_list.clear()
            for entry in entries:
                reason = unavailable.get(entry)
                if entry.location is None or not entry.openable_path:
                    reason = reason or 'Идентичность не подтверждена.'
                path = ''.join(char if char.isprintable() else '�' for char in entry.path)
                item = QListWidgetItem(('Недоступно — ' if reason else '') + _repository_label(path))
                item.setData(Qt.ItemDataRole.UserRole, entry)
                item.setToolTip(path + chr(10) + reason if reason else f'Проверить и открыть: {path}')
                if reason:
                    item.setForeground(QBrush(QColor(_WARNING_COLOR)))
                self.favorite_list.addItem(item)
                if entry == selected:
                    self.favorite_list.setCurrentItem(item)
            if entries and self.favorite_list.currentItem() is None:
                self.favorite_list.setCurrentRow(0)
        if entries:
            row_height = self.favorite_list.sizeHintForRow(0)
            if row_height <= 0:
                row_height = self.favorite_list.fontMetrics().height() + 8
            self.favorite_list.setFixedHeight(min(len(entries), _MAX_RECENT_VISIBLE_ROWS) * row_height + self.favorite_list.frameWidth() * 2 + 4)
        self.favorite_empty.setVisible(not entries)
        self.favorite_list.setVisible(bool(entries))
        self._update_favorite_actions()
        self._update_status_height()

    @property
    def favorite_repositories(self) -> tuple[FavoriteRepository, ...]:
        return tuple(self.favorite_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.favorite_list.count()))

    def _update_favorite_actions(self):
        ready = self.favorite_list.isEnabled() and self.favorite_list.currentItem() is not None
        self.favorite_open_button.setEnabled(ready)
        self.favorite_remove_button.setEnabled(ready)
        self.favorite_remove_action.setEnabled(ready)

    def _on_favorite_activated(self, item):
        if self.favorite_list.isEnabled() and item is not None:
            entry = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(entry, FavoriteRepository):
                self.favorite_repository_requested.emit(entry)

    def _remove_favorite(self):
        item = self.favorite_list.currentItem()
        if self.favorite_list.isEnabled() and item is not None:
            entry = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(entry, FavoriteRepository):
                self.favorite_remove_requested.emit(entry)

    def show_git_checking(self) -> None:
        self._set_git_status("Проверка Git…", _NEUTRAL_COLOR)

    def show_git_environment(self, environment: GitEnvironment) -> None:
        """Показывает найденную версию Git и предупреждение, если она устарела."""
        if environment.is_supported:
            self._set_git_status(
                f"Git {environment.version_text} — версия поддерживается.",
                _SUCCESS_COLOR,
            )
            return
        self._set_git_status(
            f"Обнаружена версия Git {environment.version_text}. Для работы требуется "
            f"Git {environment.minimum_text} или новее. Обновите Git: {GIT_INSTALL_URL}",
            _WARNING_COLOR,
        )

    def show_git_error(self, message: str) -> None:
        self._set_git_status(message, _ERROR_COLOR)

    def _set_git_status(self, text: str, color: str) -> None:
        self.git_status_label.setText(text)
        toned_style(self.git_status_label, f"color: {color};")
        self._update_status_height()

    def _update_status_height(self) -> None:
        """Выделяет подписи столько строк, сколько нужно при её ширине.

        ``QLabel`` с переносом слов не сообщает layout корректную высоту при
        фиксированной ширине, из-за чего текст обрезался. Высота считается для
        фактической ширины содержимого карточки.
        """
        height = max(
            self.git_status_label.heightForWidth(max(100,self.git_status_label.width())),
            _MIN_STATUS_HEIGHT,
        )
        self.git_status_label.setFixedHeight(height)
        self.git_status_label.updateGeometry()

        # Высота карточки должна учитывать новую высоту подписи сразу:
        # без этого Qt оставляет прежнюю высоту, и текст обрезается/наезжает.
        card_layout = self._card.layout()
        if card_layout is None:
            return
        card_layout.activate()
        self._card.setMinimumHeight(card_layout.sizeHint().height())
        self._card.updateGeometry()
        outer_layout = self.layout()
        if outer_layout is not None:
            outer_layout.activate()
