"""An ordinary accessible QCheckBox with a compact themed switch indicator."""

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QCheckBox, QSizePolicy

from git_visualizer.presentation.theme import colors


class SettingSwitch(QCheckBox):
    """Retain the native checked state, signals, Space key and accessibility."""

    TRACK_WIDTH = 42
    TRACK_HEIGHT = 22
    PADDING = 8
    GAP = 12

    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def hasHeightForWidth(self):  # noqa: N802
        return True

    def heightForWidth(self, width):  # noqa: N802
        text_width = max(1, width - 2*self.PADDING - self.GAP - self.TRACK_WIDTH)
        bounds = self.fontMetrics().boundingRect(
            QRect(0, 0, text_width, 1000), Qt.TextFlag.TextWordWrap.value, self.text())
        return max(self.TRACK_HEIGHT, bounds.height()) + 2*self.PADDING

    def sizeHint(self):  # noqa: N802
        width = self.fontMetrics().horizontalAdvance(self.text()) + 2*self.PADDING + self.GAP + self.TRACK_WIDTH
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self):  # noqa: N802
        # The description wraps instead of forcing the entire dialog wide.
        width = 2*self.PADDING + self.GAP + self.TRACK_WIDTH + 110
        return QSize(width, self.heightForWidth(width))

    def hitButton(self, pos):  # noqa: N802
        return self.rect().contains(pos)

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.Type.HoverEnter, QEvent.Type.HoverLeave,
                            QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        return result

    def paintEvent(self, event):  # noqa: N802
        c = colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        highlighted = enabled and (self.underMouse() or self.hasFocus() or self.isDown())
        p.setPen(Qt.PenStyle.NoPen)
        if highlighted:
            p.setBrush(QColor(c["selected" if self.isDown() else "hover"]))
            p.drawRoundedRect(QRectF(self.rect()), 6, 6)
        track = QRectF(self.width()-self.PADDING-self.TRACK_WIDTH,
                       (self.height()-self.TRACK_HEIGHT)/2,
                       self.TRACK_WIDTH, self.TRACK_HEIGHT)
        fill = c["accent" if self.isChecked() else "scroll_thumb"] if enabled else c["line"]
        p.setBrush(QColor(fill))
        p.drawRoundedRect(track, self.TRACK_HEIGHT/2, self.TRACK_HEIGHT/2)
        thumb = 16
        x = track.right()-3-thumb if self.isChecked() else track.left()+3
        p.setBrush(QColor(c["surface"] if enabled else c["disabled"]))
        p.drawEllipse(QRectF(x, track.center().y()-thumb/2, thumb, thumb))
        text_rect = QRectF(self.PADDING, 0, max(1,track.left()-self.GAP-self.PADDING), self.height())
        p.setFont(self.font())
        p.setPen(QColor(c["text" if enabled else "disabled"]))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignLeft.value | Qt.AlignmentFlag.AlignVCenter.value
                   | Qt.TextFlag.TextWordWrap.value, self.text())
        p.end()
