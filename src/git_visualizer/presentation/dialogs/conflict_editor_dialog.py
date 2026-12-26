"""Temporary worktree editor. Stage and Continue live outside this window."""
from threading import Event

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QFontDatabase, QPainter, QTextCursor
from PySide6.QtWidgets import (QDialog, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
                               QSplitter, QTabWidget, QVBoxLayout, QWidget)

from git_visualizer.domain.models.conflict_editor import contains_markers
from git_visualizer.domain.models.operation import GitOperationKind
from git_visualizer.presentation.widgets.window_style import action_row, large_dialog_layout


def _display(text):
    # QTextDocument itself uses U+2028/U+2029; distinguish these source
    # characters from actual LF without altering NBSP or literal brackets.
    return text.replace("⟦", "⟦⟦").replace("\u2028", "⟦LS⟧").replace("\u2029", "⟦PS⟧")


def _source(widget):
    import re
    return re.sub(r"⟦⟦|⟦LS⟧|⟦PS⟧", lambda m: {"⟦⟦":"⟦", "⟦LS⟧":"\u2028", "⟦PS⟧":"\u2029"}[m[0]],
                  widget.document().toRawText().replace("\u2029", "\n"))


class _Gutter(QWidget):
    def paintEvent(self, event):
        edit = self.parentWidget()
        painter = QPainter(self)
        block = edit.firstVisibleBlock()
        while block.isValid():
            top = int(edit.blockBoundingGeometry(block).translated(edit.contentOffset()).top())
            if top > event.rect().bottom():
                break
            if block.isVisible():
                painter.drawText(0, top, self.width()-5, edit.fontMetrics().height(),
                                 Qt.AlignmentFlag.AlignRight, str(block.blockNumber()+1))
            block = block.next()


class _Text(QPlainTextEdit):
    def __init__(self, parent, *, readonly):
        super().__init__(parent)
        self.setReadOnly(readonly)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.gutter = _Gutter(self)
        self.updateRequest.connect(lambda *_: self.gutter.update())
        self.blockCountChanged.connect(self._layout)
        self._layout()

    def _layout(self, *_):
        width = 8 + self.fontMetrics().horizontalAdvance("9") * len(str(self.blockCount()))
        self.setViewportMargins(width, 0, 0, 0)
        r = self.contentsRect()
        self.gutter.setGeometry(QRect(r.left(), r.top(), width, r.height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout()


class ConflictEditorDialog(QDialog):
    save_requested = Signal()
    reload_requested = Signal()

    def __init__(self, path, parent):
        super().__init__(parent)
        self.setObjectName("conflict_editor")
        self.setWindowTitle("Редактор конфликта")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(930, 580)
        self.path = path
        self.document = None
        self.permit = Event()
        self.permit.set()
        self.saving = False
        self.loading = False
        self.stale = False
        self.session = None
        self._serial = 0
        layout = large_dialog_layout(self)
        self.caption = QLabel(path, self)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.caption)
        self.explanation = QLabel(self)
        self.explanation.setWordWrap(True)
        layout.addWidget(self.explanation)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        source_area = QWidget(split)
        source_layout = QVBoxLayout(source_area)
        self.source_format = QLabel("Источники из индекса · только чтение", source_area)
        self.source_format.setWordWrap(True)
        source_layout.addWidget(self.source_format)
        self.sources = QTabWidget(source_area)
        source_layout.addWidget(self.sources)
        self.views = []
        for label in ("Общий предок (1)", "Текущий индекс, стадия 2", "Применяемая сторона, стадия 3"):
            edit = _Text(self, readonly=True)
            self.sources.addTab(edit, label)
            self.views.append(edit)
        result_area = QWidget(split)
        r = QVBoxLayout(result_area)
        self.format = QLabel("Результат из рабочего файла", self)
        self.format.setWordWrap(True)
        r.addWidget(self.format)
        self.result = _Text(self, readonly=False)
        r.addWidget(self.result)
        self.sources.currentChanged.connect(self._show_format)
        split.addWidget(source_area)
        split.addWidget(result_area)
        split.setSizes([450,450])
        layout.addWidget(split, 1)
        self.status = QLabel(self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        row = action_row()
        self.use = QPushButton("Вставить открытую стадию", self)
        self.undo = QPushButton("Отменить правку", self)
        self.reload = QPushButton("Перечитать", self)
        self.save = QPushButton("Сохранить файл", self)
        for button in (self.use, self.undo, self.reload, self.save):
            row.addWidget(button)
            button.setAutoDefault(False)
        layout.addLayout(row)
        self.result.textChanged.connect(self._actions)
        self.result.undoAvailable.connect(lambda *_: self._actions())
        self.use.clicked.connect(self._use)
        self.undo.clicked.connect(self.result.undo)
        self.reload.clicked.connect(self._reload)
        self.save.clicked.connect(self._save)
        self._actions()

    def dirty(self):
        return bool(self.document and self.result.document().isModified()
                    and _source(self.result) != self.document.work.text)

    def _actions(self):
        ready = bool(self.document and not self.saving and not self.loading)
        self.result.setReadOnly(not ready)
        self.save.setEnabled(ready and not self.stale)
        self.use.setEnabled(ready)
        self.undo.setEnabled(ready and self.result.document().isUndoAvailable())
        self.reload.setEnabled(not self.saving and not self.loading)

    def _ask(self, text):
        return QMessageBox.question(self, "Редактор конфликта", text,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def _show_format(self, *_):
        if self.document:
            self.source_format.setText("Только чтение · " + self.document.sources[self.sources.currentIndex()].format_label)

    def _use(self):
        cursor = self.result.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.insertText(_display(self.document.sources[self.sources.currentIndex()].text))
        self.result.setTextCursor(cursor)
        self.result.setFocus()

    def _reload(self):
        if not self.dirty() or self._ask("Заменить черновик текущим содержимым файла после успешного чтения?"):
            self.reload_requested.emit()

    def _save(self):
        if self.document and self.save.isEnabled():
            if contains_markers(_source(self.result)) and not self._ask("Остались строки маркеров конфликта. Сохранить только файл?"):
                return
            self.save_requested.emit()

    def text(self):
        return _source(self.result)

    def begin(self, *, write):
        self._serial += 1
        self.saving, self.loading = write, not write
        self.status.setText("Проверка и сохранение…" if write else "Чтение стадий и рабочего файла…")
        self._actions()
        return self._serial

    def loaded(self, doc, *, saved=False):
        unchanged = saved and self.document is not None and doc.file == self.document.file
        self.loading = self.saving = self.stale = False
        self.document = doc
        self.explanation.setText({
            GitOperationKind.REBASE: "Rebase: стадия 2 — уже собранная новая база, стадия 3 — переносимый коммит.",
            GitOperationKind.MERGE: "Merge: стадия 2 — текущая ветка, стадия 3 — вливаемая ветка.",
            GitOperationKind.CHERRY_PICK: "Cherry-pick: стадия 2 — текущая история, стадия 3 — применяемый коммит.",
            GitOperationKind.REVERT: "Revert: стадия 2 — текущая история, стадия 3 — сторона до отменяемого изменения.",
        }[doc.kind])
        for i, version in enumerate(doc.sources):
            self.views[i].setPlainText(_display(version.text))
            self.sources.setTabToolTip(i, version.format_label)
        self._show_format()
        self.format.setText("Рабочий файл · " + doc.work.format_label)
        self.result.setPlainText(_display(doc.work.text))
        self.result.document().setModified(False)
        self.status.setText("Файл сохранён. Индекс и операция не изменены." if saved else
                            "Сохранение не отмечает конфликт решённым и не продолжает операцию.")
        if unchanged:
            self.status.setText("Без изменений: файл не перезаписывался. Индекс и операция не изменены.")
        if any(any(c in v.text for c in "⟦\u2028\u2029") for v in (*doc.sources, doc.work)):
            self.status.setText(self.status.text() + " Обозначения: ⟦LS⟧ / ⟦PS⟧ — Unicode-разделители, ⟦⟦ — скобка.")
        self._actions()

    def failed(self, reason):
        self.saving = self.loading = False
        self.stale = True
        self.status.setText(str(reason) + " Перечитайте файл или скопируйте свой текст; автоматического слияния нет.")
        self._actions()

    def reject(self):
        if self.saving or (self.dirty() and not self._ask("Закрыть без сохранения черновика?")):
            return
        self.permit.clear()
        super().reject()

    def closeEvent(self, event):
        if self.saving:
            event.ignore()
        else:
            super().closeEvent(event)
