"""Repository tree at a pinned commit; lazy per-directory display, no checkout."""
from git_visualizer.localization import tr

from git_visualizer.presentation.widgets.window_style import WindowMetadata, action_row, large_dialog_layout
from git_visualizer.presentation.widgets.action_feedback import show_action_feedback

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QLabel, QPlainTextEdit, QPushButton,
    QTreeWidget, QTreeWidgetItem,
)

from git_visualizer.domain.models.snapshot import TREE_DISPLAY_PAGE, display_git_name, validate_snapshot_path
from git_visualizer.infrastructure.git.git_errors import (
    GitLocalReadUnavailable, GitReadLimitError, GitTimeoutError,
)
from git_visualizer.presentation.error_texts import user_message

_ROLE = Qt.ItemDataRole.UserRole
_INDICATOR = QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
_AUTO_INDICATOR = QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless


def _display_name(entry):
    return display_git_name(entry.raw_name)

def _message(error):
    if isinstance(error, GitTimeoutError):
        return tr('Превышено время ожидания Git')
    if isinstance(error, GitLocalReadUnavailable):
        return tr('Нельзя гарантировать локальное чтение объектов (partial clone или неизвестное хранилище).')
    if isinstance(error, GitReadLimitError):
        if error.unit == "entries":
            return tr('Уровень содержит более {0} элементов.', error.limit)
        return tr('Вывод превышает ограничение {0} байт.', error.limit)
    return user_message(error)


class _TreeWidget(QTreeWidget):
    enter_pressed = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.enter_pressed.emit()
            event.accept()
        else:
            super().keyPressEvent(event)


class RepositoryTreeDialog(QDialog):
    file_requested = Signal(object)
    def __init__(self, controller, view, oid, parent):
        super().__init__(parent)
        self.controller, self.view, self.oid = controller, view, oid
        self.setWindowTitle(tr('Дерево коммита'))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(900, 550)
        self._nodes = {}
        self._entries = {}
        self._levels = {}
        self._counts = {}
        self._more = {}
        self._pending = set()
        self._link_pending = None
        self._errors = {}
        self._paths = {}
        layout = large_dialog_layout(self)
        heading = WindowMetadata(tr('Снимок: {0} · /', oid))
        layout.addWidget(heading)
        self.tree = _TreeWidget()
        self.tree.setHeaderLabels([tr('Имя'), tr('Тип'), tr('Размер, байт'), "OID"])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setColumnWidth(0, 340)
        self.tree.setColumnWidth(1, 150)
        self.tree.setColumnWidth(2, 120)
        layout.addWidget(self.tree, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.link_text = QPlainTextEdit()
        self.link_text.setReadOnly(True)
        self.link_text.setMaximumHeight(95)
        self.link_text.setPlaceholderText(tr('Текст символической ссылки (не разыменовывается)'))
        self.link_text.hide()
        layout.addWidget(self.link_text)
        buttons = action_row()
        layout.addLayout(buttons)
        self.open_button = QPushButton(tr('Открыть'))
        self.retry_button = QPushButton(tr('Повторить чтение'))
        self.refresh_button = QPushButton(tr('Обновить'))
        for button in (self.open_button, self.retry_button, self.refresh_button):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        buttons.addStretch(1)
        self.open_button.clicked.connect(self._activate_current)
        self.retry_button.clicked.connect(self._retry)
        self.refresh_button.clicked.connect(lambda: controller.refresh_repository_tree(view))
        self.tree.itemExpanded.connect(self._expanded)
        self.tree.itemDoubleClicked.connect(lambda item, _column: self._activate(item))
        self.tree.enter_pressed.connect(self._activate_current)
        self.tree.currentItemChanged.connect(self._selection)
        controller.tree_loading.connect(self._loading)
        controller.tree_ready.connect(self._loaded)
        controller.tree_failed.connect(self._failed)
        controller.tree_reset.connect(self._reset)
        controller.tree_link_loading.connect(self._link_loading)
        controller.tree_link_ready.connect(self._link_loaded)
        controller.tree_link_failed.connect(self._link_failed)
        self.finished.connect(lambda: controller.close_repository_tree(view))
        self._reset(view)

    def start(self):
        self.show()
        self.tree.setFocus()
        self.controller.request_repository_tree(self.view, ())

    def _path(self, item):
        return None if item is None else self._paths.get(item.data(0, _ROLE))

    def _make_node(self, path, item, kind):
        token = "/".join(part.hex() for part in path)
        item.setData(0, _ROLE, token)
        item.setData(1, _ROLE, kind)
        self._nodes[path] = item
        self._paths[token] = path

    def _reset(self, view):
        if self.view != view:
            return
        self.tree.clear()
        self._nodes.clear()
        self._entries.clear()
        self._levels.clear()
        self._counts.clear()
        self._more.clear()
        self._pending.clear()
        self._link_pending = None
        self._errors.clear()
        self._paths.clear()
        root = QTreeWidgetItem(["/", tr('Снимок'), "", self.oid])
        self._make_node((), root, "directory")
        root.setChildIndicatorPolicy(_INDICATOR)
        self.tree.addTopLevelItem(root)
        self.tree.setCurrentItem(root)
        self.status.setText(tr('Загрузка…'))
        self._buttons()

    def _selection(self, *_):
        self.controller.cancel_tree_link(self.view)
        self._link_pending = None
        self.link_text.clear()
        self.link_text.hide()
        self._buttons()
        path = self._path(self.tree.currentItem())
        entry = self._entries.get(path)
        if path in self._errors:
            self.status.setText(self._errors[path])
        elif path in self._pending:
            self.status.setText(tr('Загрузка…'))
        elif path in self._levels:
            self._level_status(path)
        elif entry is not None:
            if not entry.addressable:
                self.status.setText(tr('Имя содержит непредставимые UTF-8 байты; действие недоступно.'))
            elif entry.is_gitlink:
                self.status.setText(tr('Подмодуль: {0}. Переход не предусмотрен.', entry.oid))
            else:
                self.status.setText(f"OID: {entry.oid}")

    def _buttons(self):
        item = self.tree.currentItem()
        path = self._path(item)
        kind = item.data(1, _ROLE) if item else None
        entry = self._entries.get(path)
        file_allowed = bool(entry is not None and entry.is_file and entry.addressable)
        if file_allowed:
            try:
                validate_snapshot_path(path)
            except ValueError:
                file_allowed = False
        allowed = path is not None and (kind in ("directory", "more")
                                         or (entry is not None and entry.addressable and entry.is_link)
                                         or file_allowed)
        self.open_button.setEnabled(allowed and path not in self._pending and path != self._link_pending)
        self.open_button.setToolTip("" if allowed else tr('Выберите доступный каталог, файл или ссылку.'))
        self.retry_button.setEnabled(path in self._errors and path not in self._pending)

    def _activate_current(self):
        item = self.tree.currentItem()
        if item is not None:
            self._activate(item)

    def _activate(self, item):
        path = self._path(item)
        if path is None:
            return
        kind = item.data(1, _ROLE)
        if kind == "more":
            self._append(path)
        elif kind == "directory":
            if path in self._errors:
                self.controller.request_repository_tree(self.view, path)
                return
            item.setExpanded(not item.isExpanded())
        elif kind == "link":
            self.controller.request_tree_link(self.view, path)
        elif kind == "file":
            try:
                validate_snapshot_path(path)
            except ValueError as error:
                self.status.setText(str(error))
                return
            self.file_requested.emit(path)

    def _retry(self):
        path = self._path(self.tree.currentItem())
        if path in self._errors:
            if path in self._entries and self._entries[path].is_link:
                self.controller.request_tree_link(self.view, path)
            else:
                self.controller.request_repository_tree(self.view, path)

    def _expanded(self, item):
        path = self._path(item)
        if (path is not None and item.data(1, _ROLE) == "directory"
                and path not in self._levels and path not in self._pending):
            self.controller.request_repository_tree(self.view, path)

    def _loading(self, view, path):
        if view != self.view:
            return
        self._pending.add(path)
        self._errors.pop(path, None)
        if path in self._nodes:
            self._nodes[path].setText(1, tr('Загрузка…'))
        if self._path(self.tree.currentItem()) == path:
            self.status.setText(tr('Загрузка…'))
        self._buttons()

    def _loaded(self, view, path, entries):
        if view != self.view or path not in self._nodes:
            return
        self._pending.discard(path)
        self._errors.pop(path, None)
        if path in self._levels:
            return
        self._levels[path], self._counts[path] = entries, 0
        self._append(path)
        self._nodes[path].setChildIndicatorPolicy(_AUTO_INDICATOR)
        self._nodes[path].setText(1, tr('Каталог') if path else tr('Снимок'))
        if path == ():
            self._nodes[path].setExpanded(True)
        if self._path(self.tree.currentItem()) == path:
            self._level_status(path)
        self._buttons()

    def _level_status(self, path):
        n = len(self._levels[path])
        self.status.setText(tr('Показано {0} из {1}', self._counts[path], n) if n else tr('Нет файлов'))

    def _append(self, path):
        node = self._nodes[path]
        selected_more = path in self._more and self.tree.currentItem() is self._more[path]
        if path in self._more:
            node.removeChild(self._more.pop(path))
        entries = self._levels[path]
        start = self._counts[path]
        end = min(start + TREE_DISPLAY_PAGE, len(entries))
        items = []
        for entry in entries[start:end]:
            child_path = (*path, entry.raw_name)
            kind = ("directory" if entry.is_directory else "link" if entry.is_link
                    else "gitlink" if entry.is_gitlink else "file")
            kind_text = {"directory": tr('Каталог'), "link": tr('Ссылка'), "gitlink": tr('Подмодуль'),
                         "file": tr('Файл')}[kind]
            if not entry.addressable:
                kind, kind_text = "invalid", tr('Имя недоступно')
            child = QTreeWidgetItem([_display_name(entry), kind_text,
                                     "" if entry.size is None else str(entry.size), entry.oid])
            self._make_node(child_path, child, kind)
            self._entries[child_path] = entry
            if kind == "directory":
                child.setChildIndicatorPolicy(_INDICATOR)
            items.append(child)
        self._counts[path] = end
        node.addChildren(items)
        if end < len(entries):
            more = QTreeWidgetItem([tr('Ещё {0}…', min(TREE_DISPLAY_PAGE, len(entries) - end))])
            more.setData(0, _ROLE, node.data(0, _ROLE))
            more.setData(1, _ROLE, "more")
            self._more[path] = more
            node.addChild(more)
        if selected_more:
            self.tree.setCurrentItem(node)
        if self._path(self.tree.currentItem()) == path:
            self._level_status(path)

    def _failed(self, view, path, error):
        if view != self.view:
            return
        self._pending.discard(path)
        self._errors[path] = _message(error)
        if path in self._nodes:
            self._nodes[path].setChildIndicatorPolicy(_INDICATOR)
            self._nodes[path].setText(1, tr('Ошибка чтения'))
        if self._path(self.tree.currentItem()) == path:
            self.status.setText(self._errors[path])
            show_action_feedback(self, tr('Не удалось прочитать каталог'), self._errors[path])
        self._buttons()

    def _link_loading(self, view, path):
        if view == self.view and self._path(self.tree.currentItem()) == path:
            self._errors.pop(path, None)
            self._link_pending = path
            self.status.setText(tr('Загрузка…'))
            self._buttons()

    def _link_loaded(self, view, path, data):
        if view == self.view and self._path(self.tree.currentItem()) == path:
            self._link_pending = None
            self.link_text.setPlainText(data.decode("utf-8", errors="backslashreplace"))
            self.link_text.show()
            self.status.setText(tr('Символическая ссылка: текст объекта, без перехода.'))
            self._buttons()

    def _link_failed(self, view, path, error):
        if view == self.view and self._path(self.tree.currentItem()) == path:
            self._link_pending = None
            self._errors[path] = _message(error)
            self.status.setText(self._errors[path])
            show_action_feedback(self, tr('Не удалось прочитать ссылку'), self._errors[path])
            self._buttons()
