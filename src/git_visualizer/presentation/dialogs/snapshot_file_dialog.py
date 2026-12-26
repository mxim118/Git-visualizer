"""Plain text snapshot viewer with virtualized line rows and exact copy."""
import html

from git_visualizer.presentation.widgets.action_feedback import show_action_feedback

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QGridLayout, QLabel, QPlainTextEdit,
    QPushButton, QSizePolicy, QStackedWidget, QTableView, QVBoxLayout, QWidget,
)

from git_visualizer.domain.models.snapshot import MAX_BLAME_LINES, MAX_BLOB_BYTES, MAX_SNAPSHOT_LINES, display_git_name
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError, GitLocalReadUnavailable, GitReadLimitError, GitTimeoutError,
)
from git_visualizer.presentation.error_texts import user_message


def _message(error):
    if isinstance(error, GitTimeoutError):
        return "Превышено время ожидания Git"
    if isinstance(error, GitLocalReadUnavailable):
        return "Нельзя гарантировать локальное чтение объектов (partial clone или неизвестное хранилище)."
    if isinstance(error, GitReadLimitError):
        unit = {"entries":"элементов", "lines":"строк"}.get(error.unit, "байт")
        return f"Вывод превышает ограничение {error.limit} {unit}."
    if (isinstance(error, GitCommandError) and error.returncode == 128
            and "could not get object info" in error.stderr.lower()):
        return "Объект выбранного снимка больше недоступен."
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
            columns = ("OID", "Автор", "Дата автора", "№", "Текст") if self.blame else ("№", "Текст")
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
                return (("граница · " if blame.boundary else "") + blame.oid,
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


class _SnapshotActions(QWidget):
    """Wrap controls within the current width rather than growing the dialog."""

    def __init__(self, buttons):
        super().__init__()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._buttons = buttons
        self._columns = 0
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        for button in buttons:
            button.setAutoDefault(False)
        self.reflow()

    def reflow(self):
        widths = [button.sizeHint().width() for button in self._buttons]
        spacing = self._grid.horizontalSpacing()
        # A QGridLayout shares column widths between rows.
        for columns in range(len(widths), 0, -1):
            required = sum(max(widths[i::columns]) for i in range(columns))
            if required + (columns - 1) * spacing <= self.width() or columns == 1:
                break
        if columns == self._columns:
            return
        self._columns = columns
        for button in self._buttons:
            self._grid.removeWidget(button)
        for i, button in enumerate(self._buttons):
            self._grid.addWidget(button, *divmod(i, columns))
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow()


class SnapshotFileDialog(QDialog):
    show_on_graph_requested = Signal(int, str)
    reveal_cancelled = Signal(int)
    def __init__(self, controller, view, target, parent):
        super().__init__(parent)
        self.controller, self.view, self.target = controller, view, target
        self.result = None
        self.loading = self.blame_loading = False
        self._reveal_oid = None
        self.setWindowTitle("Файл в коммите")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        self.heading = QLabel(f"{target.commit_oid}\n{display_git_name(b'/'.join(target.components))}")
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setWordWrap(True)
        self.heading.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.heading)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.notice = QLabel("Загрузка…")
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
        self.table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.table.verticalHeader().hide()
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
        self.blame_button = QPushButton("Кто изменил строки")
        self.reveal_button = QPushButton("Показать на графе")
        self.copy_button = QPushButton("Копировать текст")
        self.retry_button = QPushButton("Повторить чтение")
        self.dismiss = QPushButton("Закрыть")
        self.actions = _SnapshotActions((self.blame_button, self.reveal_button,
                                         self.copy_button, self.retry_button, self.dismiss))
        layout.addWidget(self.actions)
        self.blame_button.clicked.connect(self._toggle_blame)
        self.reveal_button.clicked.connect(self._request_reveal)
        self.table.selectionModel().currentChanged.connect(self._selection_changed)
        self.copy_button.clicked.connect(self.copy_all)
        self.retry_button.clicked.connect(lambda: controller.request_snapshot_file(self.view))
        self.dismiss.clicked.connect(self.reject)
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
        self.blame_button.setText("Вернуть текст" if self.model.blame else (
            "Отменить Blame" if self.blame_loading else "Кто изменил строки"))
        self.blame_button.setToolTip("" if allowed else (
            f"Лимит Blame — {MAX_BLAME_LINES} строк." if text else "Требуется непустой текст обычного файла."))
        self.actions.reflow()
        self.reveal_button.setEnabled(self._selected_blame() is not None and self._reveal_oid is None)
        self.reveal_button.setToolTip("" if self.reveal_button.isEnabled() else "Выберите строку Blame.")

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
        self.notice.setText("Загрузка…")
        self.status.setText("Загрузка…")
        self._buttons()
        self.dismiss.setFocus()

    def _loaded(self, view, target, result):
        if not self._matches(view, target):
            return
        self.loading, self.result = False, result
        self._buttons()
        size = f"Размер: {result.size} байт." if result.size is not None else ""
        if result.kind == "text":
            self.model.set_lines(result.lines)
            width = max(self.table.fontMetrics().horizontalAdvance("М"), 8)
            self.table.setColumnWidth(1, min(1_000_000, max(700, width*result.max_columns+40)))
            self.stack.setCurrentWidget(self.table)
            self.table.setCurrentIndex(self.model.index(0,1))
            self.table.setFocus()
            self.status.setText(f"{size} Строк: {len(result.lines)}.")
        elif result.kind == "link":
            self.link_text.setPlainText(result.text)
            self.stack.setCurrentWidget(self.link_text)
            self.link_text.setFocus()
            self.status.setText(f"{size} Символическая ссылка: только текст, без перехода.")
        else:
            messages = {
                "empty": "Файл пуст",
                "bom_only": "Файл содержит только UTF-8 BOM",
                "non_text": "Нет текстового просмотра",
                "too_large": f"Превышен лимит {MAX_BLOB_BYTES} байт (2 МиБ)",
                "too_many_lines": f"Строк: {result.line_count}. Превышен лимит {MAX_SNAPSHOT_LINES} строк",
                "gitlink": f"Подмодуль: {result.entry.oid}. Просмотр файла недоступен.",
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
        self.status.setText("Не удалось прочитать файл выбранного снимка.")
        show_action_feedback(self, self.status.text(), self.notice.text())
        self._buttons()
        self.retry_button.setFocus()

    def _regular_status(self):
        if self.result is not None:
            self.status.setText(f"Размер: {self.result.size} байт. Строк: {len(self.result.lines)}.")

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
        width = max(self.table.fontMetrics().horizontalAdvance("М"), 8)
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
            self.status.setText("Загрузка Blame…")
            self._buttons()

    def _blame_loaded(self, view, rows):
        if view != self.view or self.result is None:
            return
        self.blame_loading = False
        self._show_blame_rows(rows)
        message = f"Blame: {len(rows)} строк."
        if any(line.shallow for line in rows):
            message += " Shallow-репозиторий: доступна не вся история."
        if any(line.boundary for line in rows):
            message += " «граница» — предел доступной истории, не гарантия первоначального авторства."
        self.status.setText(message)
        self._buttons()

    def _blame_failed(self, view, error):
        if view == self.view and self.result is not None:
            self.blame_loading = False
            self.status.setText("Blame недоступен. " + _message(error))
            show_action_feedback(self, "Blame недоступен", _message(error))
            self._buttons()

    def _selected_blame(self):
        row = self.table.currentIndex().row()
        return self.model.blame[row] if 0 <= row < len(self.model.blame) else None

    def _selection_changed(self, *_):
        line = self._selected_blame()
        if self._reveal_oid is not None and (line is None or line.oid != self._reveal_oid):
            self._cancel_reveal()
            self.status.setText("Переход отменён: выбрана другая строка.")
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
