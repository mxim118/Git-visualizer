"""Browser-style repository tabs, using Qt's existing tab selection/scrolling."""
from __future__ import annotations
from git_visualizer.localization import tr

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QEvent
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QTabBar, QToolButton

from git_visualizer.presentation.theme import colors


class _CloseTabButton(QToolButton):
    """Unframed close affordance; keyboard and guarded closing remain available."""

    def __init__(self, bar):
        super().__init__(bar)
        self.setObjectName("repository_tab_close")
        self.setFixedSize(24, 24)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(tr('Закрыть вкладку'))
        self.clicked.connect(lambda: bar.close_for_button(self))

    def paintEvent(self, event):
        c = colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hover = self.isEnabled() and (self.underMouse() or self.hasFocus())
        if hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["selected" if self.isDown() else "hover"]))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 5, 5)
        color = "text" if hover else "muted" if self.isEnabled() else "disabled"
        p.setPen(QPen(QColor(c[color]), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.translate(self.width() / 2, self.height() / 2)
        p.drawLine(QPointF(-4, -4), QPointF(4, 4))
        p.drawLine(QPointF(4, -4), QPointF(-4, 4))
        p.end()


class RepositoryTabBar(QTabBar):
    """Browser-style tabs; Qt owns selection, scrolling and accessibility."""

    HEIGHT = 38
    MIN_WIDTH = 116
    MAX_WIDTH = 240

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("repository_tabs")
        self.setAccessibleName(tr('Вкладки репозиториев'))
        self.setDocumentMode(True)
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setUsesScrollButtons(True)
        self.setMovable(False)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self._hover_index = -1
        self._middle_pressed_button = None

    def tabSizeHint(self, index):
        # A browser-like generous tab when space permits, with bounded width for long names.
        width = max(192, min(self.MAX_WIDTH, self.fontMetrics().horizontalAdvance(self.tabText(index)) + 74))
        return QSize(width, self.HEIGHT)

    def minimumTabSizeHint(self, index):
        return QSize(self.MIN_WIDTH, self.HEIGHT)

    def tabInserted(self, index):
        super().tabInserted(index)
        button = _CloseTabButton(self)
        self.setTabButton(index, QTabBar.ButtonPosition.RightSide, button)
        self.updateGeometry()

    def tabRemoved(self, index):
        super().tabRemoved(index)
        self._hover_index = -1
        self._middle_pressed_button = None
        self.updateGeometry()

    def close_for_button(self, button):
        for index in range(self.count()):
            if self.tabButton(index, QTabBar.ButtonPosition.RightSide) is button:
                self.tabCloseRequested.emit(index)
                return

    def _close_button_at(self, position):
        if not self.isEnabled() or not self.rect().contains(position):
            return None
        index = self.tabAt(position)
        if index < 0:
            return None
        button = self.tabButton(index, QTabBar.ButtonPosition.RightSide)
        child = self.childAt(position)
        # Native overflow scroll arrows can cover actual tab rects. Only a
        # tab itself (including its close affordance) is a middle-click target.
        return button if child is None or child is button else None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            # Pin the tab identity, not its index: an asynchronous close of
            # another tab must never redirect this click.
            self._middle_pressed_button = self._close_button_at(event.position().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            button, self._middle_pressed_button = self._middle_pressed_button, None
            if button is not None and button is self._close_button_at(event.position().toPoint()):
                self.close_for_button(button)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self._middle_pressed_button = None
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def event(self, event):
        if event.type() in (QEvent.Type.UngrabMouse, QEvent.Type.WindowDeactivate):
            self._middle_pressed_button = None
        if event.type() == QEvent.Type.HoverMove:
            index = self.tabAt(event.position().toPoint())
            if index != self._hover_index:
                self._hover_index = index
                self.update()
        elif event.type() in (QEvent.Type.HoverLeave, QEvent.Type.Leave):
            self._hover_index = -1
            self.update()
        return super().event(event)

    @staticmethod
    def _active_path(rect):
        # Rounded upper corners and reverse curves at the base merge the tab
        # into the workspace, unlike an isolated pill or bordered button.
        l, r, t, b = rect.left(), rect.right(), rect.top() + 4, rect.bottom()
        path = QPainterPath(QPointF(l - 8, b))
        path.quadTo(l, b, l, b - 8)
        path.lineTo(l, t + 10)
        path.quadTo(l, t, l + 10, t)
        path.lineTo(r - 10, t)
        path.quadTo(r, t, r, t + 10)
        path.lineTo(r, b - 8)
        path.quadTo(r, b, r + 8, b)
        path.closeSubpath()
        return path

    @staticmethod
    def _repo_glyph(p, x, y, color):
        p.save()
        p.translate(x, y)
        p.setPen(QPen(QColor(color), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(-4, -3), QPointF(-1, 0))
        p.drawLine(QPointF(4, -3), QPointF(1, 0))
        p.drawLine(QPointF(0, 0), QPointF(0, 4))
        for cx, cy in ((-5, -5), (5, -5), (0, 6)):
            p.drawEllipse(QPointF(cx, cy), 2, 2)
        p.restore()

    def paintEvent(self, event):
        c = colors()
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(c["raised"]))
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        current = self.currentIndex()
        order = [i for i in range(self.count()) if i != current]
        if current >= 0:
            order.append(current)
        # Native scrolling changes tabRect; paint and hit targets remain aligned.
        for index in order:
            rect = QRectF(self.tabRect(index))
            if not rect.intersects(QRectF(self.rect())):
                continue
            active = index == current
            enabled = self.isEnabled() and self.isTabEnabled(index)
            if active:
                p.fillPath(self._active_path(rect), QColor(c["canvas"]))
            elif enabled and index == self._hover_index:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(c["hover"]))
                p.drawRoundedRect(rect.adjusted(3, 5, -3, -3), 8, 8)
            # Keyboard focus is a text/accent cue, not another bright border.
            focus = active and self.hasFocus()
            color = c["disabled" if not enabled else "accent" if focus else "text" if active else "muted"]
            mid = rect.top() + (self.HEIGHT + 4) / 2
            self._repo_glyph(p, rect.left() + 17, mid, color)
            button = self.tabButton(index, QTabBar.ButtonPosition.RightSide)
            right = min(rect.right() - 8, button.geometry().left() - 5) if button else rect.right() - 10
            label_rect = QRectF(rect.left() + 32, rect.top() + 4, max(0, right - rect.left() - 32), rect.height() - 4)
            font = self.font()
            font.setPixelSize(14)
            font.setWeight(font.Weight.Medium if active else font.Weight.Normal)
            p.setFont(font)
            p.setPen(QColor(color))
            label = p.fontMetrics().elidedText(self.tabText(index), Qt.TextElideMode.ElideRight, int(label_rect.width()))
            p.drawText(label_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
        p.end()

    def refresh_appearance(self):
        self.update()
        for index in range(self.count()):
            button = self.tabButton(index, QTabBar.ButtonPosition.RightSide)
            if button:
                button.update()
