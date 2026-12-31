"""Просмотр unified diff: подсветка добавленных и удалённых строк.

Виджет только отображает готовый ``Diff``; Git здесь не запускается. Для больших
diff Application заранее обрезает текст и выставляет ``is_truncated``.
"""

from __future__ import annotations
from git_visualizer.localization import tr, translated_static

from git_visualizer.presentation.theme import toned_style
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel

from enum import Enum
from git_visualizer.presentation.theme import colors

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor, QTextFormat,
)
from PySide6.QtWidgets import (
    QLabel,
    QHBoxLayout,
    QPushButton,
    QPlainTextEdit,
    QStackedWidget, QTextEdit,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.models import Diff
from git_visualizer.presentation.widgets.side_by_side_view import REASONS, SideBySideView

ADDED_BACKGROUND = QColor("#dcfce7")
DELETED_BACKGROUND = QColor("#fee2e2")
HUNK_COLOR = QColor("#1d4ed8")
HEADER_COLOR = QColor("#64748b")
NOTE_COLOR = QColor("#b45309")

_EMPTY_DIFF_TEXT = "Для этого файла нет текстового diff."
_BINARY_DIFF_TEXT = "Бинарный файл: текстовый diff недоступен."
_TRUNCATED_TEXT = "Diff обрезан: показана только часть изменений."


class DiffLineKind(Enum):
    """Вид строки unified diff для подсветки."""

    ADDED = "added"
    DELETED = "deleted"
    HUNK = "hunk"
    HEADER = "header"
    NOTE = "note"
    CONTEXT = "context"


def classify_diff_line(line: str) -> DiffLineKind:
    """Определяет вид строки diff по префиксу.

    Заголовки файлов (``---``/``+++``) проверяются раньше строк с ``-``/``+``,
    иначе они выглядели бы удалённой/добавленной строкой. ``diff --cc`` и
    ``diff --combined`` — заголовки объединённого diff конфликтующего файла.
    """
    if line.startswith("diff --"):
        return DiffLineKind.HEADER
    if line.startswith(("index ", "new file ", "deleted file ",
                        "similarity ", "dissimilarity ", "rename ", "copy ",
                        "old mode ", "new mode ", "* Unmerged path ")):
        return DiffLineKind.HEADER
    if line.startswith(("--- ", "+++ ")):
        return DiffLineKind.HEADER
    if line.startswith("@@"):
        return DiffLineKind.HUNK
    if line.startswith("+"):
        return DiffLineKind.ADDED
    if line.startswith("-"):
        return DiffLineKind.DELETED
    if line.startswith("\\ No newline at end of file"):
        return DiffLineKind.NOTE
    return DiffLineKind.CONTEXT


class _DiffHighlighter(QSyntaxHighlighter):
    """Подсвечивает строки diff: добавленные — зелёным, удалённые — красным."""

    def __init__(self, document) -> None:
        super().__init__(document)
        self.refresh_appearance()

    def refresh_appearance(self):
        c = colors()
        self._formats = {
            DiffLineKind.ADDED: _format(QColor(c['add']), QColor(c['add_text'])),
            DiffLineKind.DELETED: _format(QColor(c['delete']), QColor(c['delete_text'])),
            DiffLineKind.HUNK: _format(QColor(c['hunk']), QColor(c['hunk_text']), bold=True),
            DiffLineKind.HEADER: _format(None, QColor(c['muted'])),
            DiffLineKind.NOTE: _format(None, QColor(c['warning'])),
        }

    def highlightBlock(self, text: str) -> None:
        result = self._formats.get(classify_diff_line(text))
        if result is not None:
            self.setFormat(0, len(text), result)


def _format(
    background: QColor | None,
    foreground: QColor,
    *,
    bold: bool = False,
) -> QTextCharFormat:
    char_format = QTextCharFormat()
    char_format.setForeground(foreground)
    if background is not None:
        char_format.setBackground(background)
    if bold:
        char_format.setFontWeight(QFont.Weight.Bold)
    return char_format


class _DiffEditor(QPlainTextEdit):
    """Full-width tints for visible unified diff rows, never for the whole file."""

    def __init__(self):
        super().__init__()
        self._band_key = None
        self._band_timer = QTimer(self)
        self._band_timer.setSingleShot(True)
        self._band_timer.timeout.connect(self.sync_bands)
        self.updateRequest.connect(lambda *_: self._band_timer.start(0)
                                   if not self._band_timer.isActive() else None)

    def sync_bands(self):
        block = self.firstVisibleBlock()
        step = max(1, self.fontMetrics().lineSpacing())
        count = self.viewport().height() // step + 3
        c = colors()
        key = (self.document().revision(), block.blockNumber(), count, c["hunk"])
        if key == self._band_key:
            return
        self._band_key = key
        shades = {DiffLineKind.ADDED: c["add"], DiffLineKind.DELETED: c["delete"],
                  DiffLineKind.HUNK: c["hunk"]}
        selections = []
        for _ in range(count):
            if not block.isValid():
                break
            shade = shades.get(classify_diff_line(block.text()))
            if shade:
                selection = QTextEdit.ExtraSelection()
                selection.cursor = QTextCursor(block)
                selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                selection.format.setBackground(QColor(shade))
                selections.append(selection)
            block = block.next()
        self.setExtraSelections(selections)


class DiffView(QWidget):
    """Панель diff: заголовок, база сравнения, уведомление и текст."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("diff_view")
        self._last_diff: Diff | None = None

        self.header_label = QLabel()
        self.header_label.setObjectName("diff_header")
        self.header_label.setTextFormat(Qt.TextFormat.PlainText)
        self.header_label.setProperty("typographyRole", "heading")
        self.header_label.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.header_label.setWordWrap(True)

        self.base_label = QLabel()
        self.base_label.setObjectName("diff_base")
        self.base_label.setTextFormat(Qt.TextFormat.PlainText)
        toned_style(self.base_label, "color: #64748b;")
        self.base_label.setWordWrap(True)

        self.notice_label = QLabel()
        self.notice_label.setObjectName("diff_notice")
        toned_style(self.notice_label,
            "color: #92400e; background: #fef3c7; padding: 4px;"
        )
        self.notice_label.setWordWrap(True)
        self.notice_label.hide()

        self.message_label = ShimmerLabel()
        self.message_label.setObjectName("diff_message")
        self.message_label.setWordWrap(True)
        self.message_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )

        self.editor = _DiffEditor()
        self.editor.setObjectName("diff_text")
        self.editor.setReadOnly(True)
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        self.editor.setTabStopDistance(40)
        self._highlighter = _DiffHighlighter(self.editor.document())

        self.stack = QStackedWidget()
        self.stack.setObjectName("diff_stack")
        self.stack.addWidget(self.editor)
        self.stack.addWidget(self.message_label)
        self.side_view = SideBySideView()
        self.stack.addWidget(self.side_view)
        self.mode_bar = QWidget()
        mode = QHBoxLayout(self.mode_bar)
        mode.setContentsMargins(0, 0, 0, 0)
        self.unified_button = QPushButton(tr('Единый'))
        self.unified_button.setObjectName("diff_mode_unified")
        self.side_button = QPushButton(tr('Рядом'))
        self.side_button.setObjectName("diff_mode_side_by_side")
        self.unified_button.setCheckable(True)
        self.side_button.setCheckable(True)
        self.unified_button.clicked.connect(lambda: self._set_side_mode(False))
        self.side_button.clicked.connect(lambda: self._set_side_mode(True))
        self.side_reason = QLabel()
        self.side_reason.setWordWrap(True)
        mode.addWidget(self.unified_button)
        mode.addWidget(self.side_button)
        mode.addWidget(self.side_reason, 1)
        self._side_rendered = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.header_label)
        layout.addWidget(self.base_label)
        layout.addWidget(self.notice_label)
        layout.addWidget(self.mode_bar)
        layout.addWidget(self.stack, 1)

        self.clear()

    @property
    def text(self) -> str:
        return self.editor.toPlainText()

    @property
    def message_text(self) -> str:
        return self.message_label.text()

    @property
    def notice_text(self) -> str:
        return self.notice_label.text() if not self.notice_label.isHidden() else ""

    @property
    def is_editor_visible(self) -> bool:
        return self.stack.currentWidget() is self.editor

    def refresh_appearance(self):
        self._highlighter.refresh_appearance()
        self._highlighter.rehighlight()
        self.editor.sync_bands()
        for table in self.side_view.tables:
            table.viewport().update()

    def show_diff(self, diff: Diff, *, title: str, base_text: str) -> None:
        """Показывает готовый diff; бинарный и пустой текст — сообщением."""
        if self._last_diff is not None and self._last_diff.side_by_side is not None:
            self.editor.clear()
        self.message_label.stop_loading()
        self._last_diff = diff
        self._reset_side()
        pair = diff.side_by_side
        if pair is not None:
            self.mode_bar.show()
            self.side_button.setEnabled(pair.reason is None and bool(pair.rows))
            self.side_reason.setText("" if pair.reason is None else translated_static(REASONS).get(pair.reason, tr('Режим недоступен.')))
        self.header_label.setText(title)
        self.base_label.setText(base_text)
        self.notice_label.setVisible(diff.is_truncated)
        if diff.is_truncated:
            self.notice_label.setText(tr(_TRUNCATED_TEXT))

        if diff.is_binary:
            self._show_message(tr(_BINARY_DIFF_TEXT))
            return
        if not diff.text.strip():
            self._show_message(tr('Diff превышает предел чтения; текст не получен.') if diff.is_truncated else tr(_EMPTY_DIFF_TEXT))
            return

        self.editor.setPlainText(diff.text)
        self.editor.moveCursor(QTextCursor.MoveOperation.Start)
        self.stack.setCurrentWidget(self.editor)

    def show_message(
        self, message: str, *, title: str = "", base_text: str = "", phrases=()
    ) -> None:
        """Показывает сообщение вместо текста (загрузка, ошибка, пустое состояние)."""
        if self._last_diff is not None and self._last_diff.side_by_side is not None:
            self.editor.clear()
        self._last_diff = None
        self._reset_side()
        self.header_label.setText(title)
        self.base_label.setText(base_text)
        self.notice_label.hide()
        self._show_message(message)
        if phrases:
            self.message_label.start_loading(message,*phrases)

    def _reset_side(self):
        self.mode_bar.hide()
        self.side_view.clear()
        self._side_rendered = False
        self.unified_button.setChecked(True)
        self.side_button.setChecked(False)
        self.side_button.setEnabled(False)
        self.side_reason.clear()

    def _set_side_mode(self, enabled):
        diff = self._last_diff
        pair = diff.side_by_side if diff is not None else None
        if pair is None:
            return
        if enabled and self.side_button.isEnabled():
            if not self._side_rendered:
                self.side_view.show_model(pair)
                self._side_rendered = True
            self.stack.setCurrentWidget(self.side_view)
            self.side_button.setChecked(True)
            self.unified_button.setChecked(False)
        else:
            if self.stack.currentWidget() is self.side_view:
                self.stack.setCurrentWidget(self.editor)
            self.side_button.setChecked(False)
            self.unified_button.setChecked(True)

    def release_historical(self):
        if self._last_diff is not None and self._last_diff.side_by_side is not None:
            self.clear()

    def clear(self, message: str | None = None) -> None:
        self.show_message(tr("Выберите файл, чтобы увидеть diff.") if message is None else message)

    def _show_message(self, message: str) -> None:
        self.message_label.setText(message)
        self.stack.setCurrentWidget(self.message_label)
