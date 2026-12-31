"""Plain text snapshot viewer with virtualized line rows and exact copy."""
from git_visualizer.localization import tr
import html

from git_visualizer.presentation.widgets.action_feedback import show_action_feedback
from git_visualizer.presentation.widgets.window_style import ResponsiveActions, WindowMetadata, large_dialog_layout

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QLabel, QPlainTextEdit,
    QPushButton, QStackedWidget, QTableView,
)

from git_visualizer.domain.models.snapshot import MAX_BLAME_LINES, MAX_BLOB_BYTES, MAX_SNAPSHOT_LINES, display_git_name
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError, GitLocalReadUnavailable, GitReadLimitError, GitTimeoutError,
)
from git_visualizer.presentation.error_texts import user_message


def _message(error):
    if isinstance(error, GitTimeoutError):
        return tr('Превышено время ожидания Git')
    if isinstance(error, GitLocalReadUnavailable):
        return tr('Нельзя гарантировать локальное чтение объектов (partial clone или неизвестное хранилище).')
    if isinstance(error, GitReadLimitError):
        unit = {"entries":tr('элементов'), "lines":tr('строк')}.get(error.unit, tr('байт'))
        return tr('Вывод превышает ограничение {0} {1}.', error.limit, unit)
    if (isinstance(error, GitCommandError) and error.returncode == 128
            and "could not get object info" in error.stderr.lower()):
        return tr('Объект выбранного снимка больше недоступен.')
    if isinstance(error, ValueError):
        return str(error)
    return user_message(error)


class SnapshotLineModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.lines = ()
        self.blame = ()

    def set_lines(self, lines):
        self.beginResetModel()
        self.lines = lines
        self.blame = ()
        self.endResetModel()

    def set_blame(self, rows):
        self.beginResetModel()
        self.blame = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.lines)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else (5 if self.blame else 2)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            columns = ("OID", tr('Автор'), tr('Дата автора'), "№", tr('Текст')) if self.blame else ("№", tr('Текст'))
            return columns[section] if 0 <= section < len(columns) else None
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        offset = 3 if self.blame else 0
        if role == Qt.ItemDataRole.DisplayRole:
            if self.blame and col < 3:
                blame = self.blame[row]
                return ((tr('граница · ') if blame.boundary else "") + blame.oid,
                        blame.author, blame.authored_at.isoformat(sep=" ",timespec="seconds"))[col]
            if col == offset:
                return row+1
            return self.lines[row].replace("\r", "␍").replace("\u2028", "␤").replace("\u2029", "¶")
        if role == Qt.ItemDataRole.ToolTipRole and self.blame and col < 3:
            line = self.blame[row]
            info = f"{line.oid}\n{line.author}\n{line.authored_at.isoformat(sep=' ',timespec='seconds')}\n{line.summary}"
            return "<span>"+html.escape(info).replace("\n","<br>")+"</span>"
        if role == Qt.ItemDataRole.TextAlignmentRole and col == offset:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.UserRole and col == offset+1:
            return self.lines[row]
        return None


class SnapshotFileDialog(QDialog):
    show_on_graph_requested = Signal(int, str)
    reveal_cancelled = Signal(int)
    def __init__(self, controller, view, target, parent):
        super().__init__(parent)
        self.controller, self.view, self.target = controller, view, target
        self.result = None
        self.loading = self.blame_loading = False
        self._reveal_oid = None
        self.setWindowTitle(tr('Файл в коммите'))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = large_dialog_layout(self)
        self.heading = WindowMetadata(f"{target.commit_oid}\n{display_git_name(b'/'.join(target.components))}")
        layout.addWidget(self.heading)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.notice = QLabel(tr('Загрузка…'))
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        self.notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(self.notice)
        self.table = QTableView()
        self.table.setObjectName("snapshot_file_lines")
        self.model = SnapshotLineModel(self.table)
        self.table.setModel(self.model)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ContiguousSelection)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(True)
        self.table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self.table.setFont(font)
        self.table.verticalHeader().setDefaultSectionSize(self.table.fontMetrics().height()+6)
        self.table.setColumnWidth(0, 80)
        self.stack.addWidget(self.table)
        self.link_text = QPlainTextEdit()
        self.link_text.setReadOnly(True)
        self.link_text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.stack.addWidget(self.link_text)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.blame_button = QPushButton(tr('Кто изменил строки'))
        self.reveal_button = QPushButton(tr('Показать на графе'))
        self.copy_button = QPushButton(tr('Копировать текст'))
        self.retry_button = QPushButton(tr('Повторить чтение'))
        self.actions = ResponsiveActions((self.blame_button, self.reveal_button,
                                          self.copy_button, self.retry_button))
        layout.addWidget(self.actions)
        self.blame_button.clicked.connect(self._toggle_blame)
        self.reveal_button.clicked.connect(self._request_reveal)
        self.table.selectionModel().currentChanged.connect(self._selection_changed)
        self.copy_button.clicked.connect(self.copy_all)
        self.retry_button.clicked.connect(lambda: controller.request_snapshot_file(self.view))
        shortcut = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        shortcut.activated.connect(self.copy_selected)
        controller.snapshot_file_loading.connect(self._loading)
        controller.snapshot_file_ready.connect(self._loaded)
        controller.snapshot_file_failed.connect(self._failed)
        controller.blame_loading.connect(self._blame_loading)
        controller.blame_ready.connect(self._blame_loaded)
        controller.blame_failed.connect(self._blame_failed)
        self.finished.connect(lambda: controller.close_snapshot_file(self.view))
        self._buttons()

    def start(self):
        # Size in logical pixels and include native frame margins after showing.
        self.resize(930, 560)
        self.show()
        area = self.screen().availableGeometry()
        frame = self.frameGeometry()
        if not area.contains(frame):
            self.resize(min(self.width(), area.width() - (frame.width() - self.width())),
                        min(self.height(), area.height() - (frame.height() - self.height())))
            frame = self.frameGeometry()
            self.move(max(area.left(), min(frame.left(), area.right() - frame.width() + 1)),
                      max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1)))
        self.controller.request_snapshot_file(self.view)

    def _matches(self, view, target):
        return view == self.view and target == self.target

    def _buttons(self):
        self.copy_button.setEnabled(self.result is not None and self.result.kind in ("text", "link"))
        self.retry_button.setEnabled(not self.loading)
        text = self.result is not None and self.result.kind == "text" and bool(self.result.lines)
        allowed = text and len(self.result.lines) <= MAX_BLAME_LINES
        self.blame_button.setEnabled(bool(allowed))
        self.blame_button.setText(tr('Вернуть текст') if self.model.blame else (
            tr('Отменить Blame') if self.blame_loading else tr('Кто изменил строки')))
        self.blame_button.setToolTip("" if allowed else (
            tr('Лимит Blame — {0} строк.', MAX_BLAME_LINES) if text else tr('Требуется непустой текст обычного файла.')))
        self.actions.reflow()
        self.reveal_button.setEnabled(self._selected_blame() is not None and self._reveal_oid is None)
        self.reveal_button.setToolTip("" if self.reveal_button.isEnabled() else tr('Выберите строку Blame.'))

    def _clear(self):
        self._cancel_reveal()
        self.blame_loading = False
        self.result = None
        self.model.set_lines(())
        self.link_text.clear()
        self.stack.setCurrentWidget(self.notice)

    def _loading(self, view, target):
        if not self._matches(view, target):
            return
        self.loading = True
        self._clear()
        self.notice.setText(tr('Загрузка…'))
        self.status.setText(tr('Загрузка…'))
        self._buttons()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _loaded(self, view, target, result):
        if not self._matches(view, target):
            return
        self.loading, self.result = False, result
        self._buttons()
        size = tr('Размер: {0} байт.', result.size) if result.size is not None else ""
        if result.kind == "text":
            self.model.set_lines(result.lines)
            width = max(self.table.fontMetrics().horizontalAdvance(tr('М')), 8)
            self.table.setColumnWidth(1, min(1_000_000, max(700, width*result.max_columns+40)))
            self.stack.setCurrentWidget(self.table)
            self.table.setCurrentIndex(self.model.index(0,1))
            self.table.setFocus()
            self.status.setText(tr('{0} Строк: {1}.', size, len(result.lines)))
        elif result.kind == "link":
            self.link_text.setPlainText(result.text)
            self.stack.setCurrentWidget(self.link_text)
            self.link_text.setFocus()
            self.status.setText(tr('{0} Символическая ссылка: только текст, без перехода.', size))
        else:
            messages = {
                "empty": tr('Файл пуст'),
                "bom_only": tr('Файл содержит только UTF-8 BOM'),
                "non_text": tr('Нет текстового просмотра'),
                "too_large": tr('Превышен лимит {0} байт (2 МиБ)', MAX_BLOB_BYTES),
                "too_many_lines": tr('Строк: {0}. Превышен лимит {1} строк', result.line_count, MAX_SNAPSHOT_LINES),
                "gitlink": tr('Подмодуль: {0}. Просмотр файла недоступен.', result.entry.oid),
            }
            self.notice.setText(messages[result.kind])
            self.stack.setCurrentWidget(self.notice)
            self.status.setText(size)
            self.retry_button.setFocus()
        self._buttons()

    def _failed(self, view, target, error):
        if not self._matches(view, target):
            return
        self.loading = False
        self._clear()
        self.notice.setText(_message(error))
        self.status.setText(tr('Не удалось прочитать файл выбранного снимка.'))
        show_action_feedback(self, self.status.text(), self.notice.text())
        self._buttons()
        self.retry_button.setFocus()

    def _regular_status(self):
        if self.result is not None:
            self.status.setText(tr('Размер: {0} байт. Строк: {1}.', self.result.size, len(self.result.lines)))

    def _toggle_blame(self):
        if not self.blame_button.isEnabled():
            return
        if self.model.blame or self.blame_loading:
            self._cancel_reveal()
            self.controller.cancel_snapshot_blame(self.view)
            self.blame_loading = False
            self._show_blame_rows(())
            self._regular_status()
        else:
            self.controller.request_snapshot_blame(self.view)
        self._buttons()

    def _show_blame_rows(self, rows):
        row = max(0, self.table.currentIndex().row())
        self.model.set_blame(rows)
        width = max(self.table.fontMetrics().horizontalAdvance(tr('М')), 8)
        text_width = min(1_000_000, max(700, width*self.result.max_columns+40))
        if rows:
            # Metadata widens the scrollable table, never the outer window.
            self.table.setColumnWidth(0, min(330, (max(len(line.oid) for line in rows)+10)*width))
            self.table.setColumnWidth(1, 120)
            self.table.setColumnWidth(2, 210)
            self.table.setColumnWidth(3, 65)
            self.table.setColumnWidth(4, text_width)
        else:
            self.table.setColumnWidth(0, 80)
            self.table.setColumnWidth(1, text_width)
        index = self.model.index(min(row, len(self.result.lines)-1),0)
        self.table.setCurrentIndex(index)
        self.table.scrollTo(index)
        self.table.horizontalScrollBar().setValue(0)
        self.table.setFocus()

    def _blame_loading(self, view):
        if view == self.view and self.result is not None:
            self.blame_loading = True
            self.status.setText(tr('Загрузка Blame…'))
            self._buttons()

    def _blame_loaded(self, view, rows):
        if view != self.view or self.result is None:
            return
        self.blame_loading = False
        self._show_blame_rows(rows)
        message = tr('Blame: {0} строк.', len(rows))
        if any(line.shallow for line in rows):
            message += tr(' Shallow-репозиторий: доступна не вся история.')
        if any(line.boundary for line in rows):
            message += tr(' «граница» — предел доступной истории, не гарантия первоначального авторства.')
        self.status.setText(message)
        self._buttons()

    def _blame_failed(self, view, error):
        if view == self.view and self.result is not None:
            self.blame_loading = False
            self.status.setText(tr('Blame недоступен. ') + _message(error))
            show_action_feedback(self, tr('Blame недоступен'), _message(error))
            self._buttons()

    def _selected_blame(self):
        row = self.table.currentIndex().row()
        return self.model.blame[row] if 0 <= row < len(self.model.blame) else None

    def _selection_changed(self, *_):
        line = self._selected_blame()
        if self._reveal_oid is not None and (line is None or line.oid != self._reveal_oid):
            self._cancel_reveal()
            self.status.setText(tr('Переход отменён: выбрана другая строка.'))
        self._buttons()

    def _cancel_reveal(self):
        if self._reveal_oid is not None:
            self._reveal_oid = None
            self.reveal_cancelled.emit(self.view)

    def _request_reveal(self):
        line = self._selected_blame()
        if line is None or self._reveal_oid is not None:
            return
        self._reveal_oid = line.oid
        self._buttons()
        self.show_on_graph_requested.emit(self.view, line.oid)

    def is_reveal_current(self, oid):
        return self._reveal_oid == oid and bool(self.model.blame)

    def show_reveal_status(self, message, *, done=False):
        if done:
            self._reveal_oid = None
        self.status.setText(message)
        self._buttons()

    def show_reveal_error(self, message, error):
        self.show_reveal_status(message + " " + _message(error), done=True)
        show_action_feedback(self, message, _message(error))

    def copy_all(self):
        if self.result is not None and self.result.kind in ("text", "link"):
            QApplication.clipboard().setText(self.result.text)

    def copy_selected(self):
        if self.result is None or self.result.kind != "text":
            return
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        if not rows:
            self.copy_all()
            return
        lines = self.result.lines
        # The table selects complete rows. Preserve the final LF if that
        # selected row really ended with LF in the normalized source.
        data = "".join(lines[row] + ("\n" if row < len(lines)-1 or self.result.text.endswith("\n") else "")
                       for row in rows)
        QApplication.clipboard().setText(data)
