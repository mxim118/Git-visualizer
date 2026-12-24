"""Plain text snapshot viewer with virtualized line rows and exact copy."""
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit,
    QPushButton, QStackedWidget, QTableView, QVBoxLayout,
)

from git_visualizer.domain.models.snapshot import MAX_BLOB_BYTES, MAX_SNAPSHOT_LINES, display_git_name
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
        unit = "элементов" if error.unit == "entries" else "байт"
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

    def set_lines(self, lines):
        self.beginResetModel()
        self.lines = lines
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.lines)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 2

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return ("№", "Текст")[section] if 0 <= section < 2 else None
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 0:
                return index.row()+1
            # The protocol is LF-only. Avoid Qt treating isolated CR and
            # Unicode line/paragraph separators as extra visual lines.
            return self.lines[index.row()].replace("\r", "␍").replace("\u2028", "␤").replace("\u2029", "¶")
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() == 0:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.UserRole and index.column() == 1:
            return self.lines[index.row()]
        return None


class SnapshotFileDialog(QDialog):
    def __init__(self, controller, view, target, parent):
        super().__init__(parent)
        self.controller, self.view, self.target = controller, view, target
        self.result = None
        self.loading = False
        self.setWindowTitle("Файл в коммите")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(930, 560)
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
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.copy_button = QPushButton("Копировать текст")
        self.retry_button = QPushButton("Повторить чтение")
        self.dismiss = QPushButton("Закрыть")
        for button in (self.copy_button, self.retry_button, self.dismiss):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        self.copy_button.clicked.connect(self.copy_all)
        self.retry_button.clicked.connect(lambda: controller.request_snapshot_file(self.view))
        self.dismiss.clicked.connect(self.reject)
        shortcut = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        shortcut.activated.connect(self.copy_selected)
        controller.snapshot_file_loading.connect(self._loading)
        controller.snapshot_file_ready.connect(self._loaded)
        controller.snapshot_file_failed.connect(self._failed)
        self.finished.connect(lambda: controller.close_snapshot_file(self.view))
        self._buttons()

    def start(self):
        self.show()
        self.controller.request_snapshot_file(self.view)

    def _matches(self, view, target):
        return view == self.view and target == self.target

    def _buttons(self):
        self.copy_button.setEnabled(self.result is not None and self.result.kind in ("text", "link"))
        self.retry_button.setEnabled(not self.loading)

    def _clear(self):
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
        self._buttons()
        self.retry_button.setFocus()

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
