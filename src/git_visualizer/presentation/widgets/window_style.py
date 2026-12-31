"""Real workspace overlays and native large-dialog layout helpers.

The search card style belongs to actual overlays inside a workspace. Native
dialogs keep their OS title bar and ordinary native content, not a second
card/title pretending to be an overlay. Geometry and dismissal guards are
independent of these visual styles.
"""
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style
from math import ceil

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QPalette, QTextOption
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QScrollArea,
    QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)

from git_visualizer.presentation.widgets.action_feedback import show_action_feedback


CARD_MARGINS = (16, 14, 16, 14)
CARD_SPACING = 10
ROW_SPACING = 8
TITLE_STYLE = "font-weight: 600; font-size: 14px;"


def style_card(card):
    card.setProperty("gitDialogCard", True)
    name = card.objectName()
    card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    toned_style(card,
        f"#{name} {{"
        "  background: palette(base);"
        "  border: 1px solid palette(mid);"
        "  border-radius: 8px;"
        "}"
    )


def style_backdrop(overlay):
    overlay.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    toned_style(overlay,
        f"#{overlay.objectName()} {{ background: rgba(15, 23, 42, 110); }}"
    )


def style_title(label):
    label.setProperty("typographyRole", "heading")
    label.setStyleSheet(TITLE_STYLE)


def card_layout(card):
    layout = QVBoxLayout(card)
    layout.setContentsMargins(*CARD_MARGINS)
    layout.setSpacing(CARD_SPACING)
    return layout


def action_row():
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(ROW_SPACING)
    return layout


def fit_overlay(overlay, card, *, preferred_width, preferred_min_height):
    parent = overlay.parentWidget()
    if parent is None:
        return
    overlay.setGeometry(parent.rect())
    # Margins shrink before content does on smaller logical screens.
    horizontal = min(40, max(0, parent.width() - 460))
    vertical = min(24, max(0, parent.height() - 360))
    card.setFixedWidth(max(1, min(preferred_width, parent.width() - horizontal)))
    card.setMinimumHeight(max(0, min(preferred_min_height, parent.height() - vertical)))


def style_dialog_button(button, *, role):
    """Mark an explicit visual role, including already-polished ButtonBox buttons."""
    button.setProperty(role, True)
    style = button.style()
    style.unpolish(button)
    style.polish(button)
    button.update()


def dialog_layout(dialog):
    """Common native dialog surface, margins, and screen-fit behavior."""
    dialog.setProperty("gitDialog", True)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(*CARD_MARGINS)
    layout.setSpacing(CARD_SPACING)
    _DialogScreenFit(dialog)
    return layout


def large_dialog_layout(dialog, *, scrollable=False, footer=None):
    """Use one native content surface and the OS title bar.

    No duplicate heading, nested decorative frame, or forced white card on a
    separate background. Keep existing scroll/fit, native X/Esc and guarded
    Apply/Cancel behavior. Small forms share the same content styling.
    """
    dialog.setProperty("largeWindow", True)
    layout = dialog_layout(dialog)
    if not scrollable:
        return layout
    scroll = QScrollArea(dialog)
    scroll.setObjectName("large_window_scroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    # Match the native dialog palette rather than creating a second white card.
    scroll.setBackgroundRole(QPalette.ColorRole.Window)
    scroll.viewport().setBackgroundRole(QPalette.ColorRole.Window)
    scroll.viewport().setAutoFillBackground(True)
    body = QWidget()
    body.setObjectName("large_window_form")
    body.setBackgroundRole(QPalette.ColorRole.Window)
    body.setAutoFillBackground(True)
    inner = QVBoxLayout(body)
    inner.setContentsMargins(0, 0, 0, 0)
    inner.setSpacing(CARD_SPACING)
    scroll.setWidget(body)
    layout.addWidget(scroll, 1)
    if footer is not None:
        layout.addWidget(footer)
    return inner


class _DialogScreenFit(QObject):
    def __init__(self, dialog):
        super().__init__(dialog)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fit)
        dialog.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is self.parent() and event.type() == QEvent.Type.Show:
            self._timer.start(0)
        return False

    def _fit(self):
        dialog = self.parent()
        if not dialog.isVisible():
            return
        area = dialog.screen().availableGeometry()
        frame = dialog.frameGeometry()
        if area.contains(frame):
            return
        dialog.resize(
            min(dialog.width(), max(1, area.width() - (frame.width() - dialog.width()))),
            min(dialog.height(), max(1, area.height() - (frame.height() - dialog.height()))),
        )
        frame = dialog.frameGeometry()
        QWidget.move(dialog,
            max(area.left(), min(frame.left(), area.right() - frame.width() + 1)),
            max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1)),
        )


class BusyGuardedDialog(QDialog):
    """Keep the former Close-button guard when native X/Esc is the sole exit."""

    _busy = False

    def _explain_busy_close(self):
        show_action_feedback(
            self, tr('Окно нельзя закрыть'),
            tr('Дождитесь завершения операции Git и обновления состояния.'),
        )

    def reject(self):
        if self._busy:
            self._explain_busy_close()
        else:
            super().reject()

    def closeEvent(self, event):  # noqa: N802 (Qt API)
        if self._busy:
            self._explain_busy_close()
            event.ignore()
        else:
            super().closeEvent(event)

    def close_for_owner(self):
        """The repository owner is being retired, not a local cancel action."""
        self.done(QDialog.DialogCode.Rejected)


class WindowMetadata(QTextEdit):
    """Selectable exact metadata wraps even an uninterrupted OID or path."""

    def __init__(self, text, *, max_lines=4):
        super().__init__()
        self._max_lines = max_lines
        self.setObjectName("window_metadata")
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Base, palette.color(QPalette.ColorRole.Window))
        self.setPalette(palette)
        self.document().setDocumentMargin(0)
        self.setPlainText(text)
        self.document().documentLayout().documentSizeChanged.connect(self._fit_height)
        self._fit_height()

    def _fit_height(self, *_):
        line_height = self.fontMetrics().lineSpacing()
        height = min(line_height * self._max_lines + 4,
                     max(line_height + 2, ceil(self.document().size().height()) + 2))
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_height()


class ResponsiveActions(QWidget):
    """Compact footer buttons wrap into rows at smaller widths/DPI."""

    def __init__(self, buttons):
        super().__init__()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(ROW_SPACING)
        self._buttons = tuple(buttons)
        self._columns = 0
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        for button in buttons:
            button.setAutoDefault(False)
        self.reflow()

    def reflow(self):
        widths = [button.sizeHint().width() for button in self._buttons]
        spacing = self._grid.horizontalSpacing()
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
