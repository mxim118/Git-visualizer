"""Compact drawn arrows over native Qt combo and spinbox subcontrols."""

from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QTextCharFormat
from PySide6.QtWidgets import (QAbstractSpinBox, QCalendarWidget, QCheckBox, QComboBox,
                               QDateEdit, QSpinBox, QStyle, QStyleOptionButton,
                               QStyleOptionComboBox, QStyleOptionSpinBox, QStylePainter, QToolButton)

from git_visualizer.presentation.theme import colors
from git_visualizer.presentation.widgets.action_menu import command_icon


def _chevron(painter, rect, down=True, enabled=True):
    if rect.isEmpty():
        return
    c = colors()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(c["muted" if enabled else "disabled"]), 1.4,
                        Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    x, y = rect.center().x()+.5, rect.center().y()+.5
    direction = 1 if down else -1
    tip = QPointF(x, y+1.9*direction)
    painter.drawLine(QPointF(x-3.5,y-1.6*direction), tip)
    painter.drawLine(tip,QPointF(x+3.5,y-1.6*direction))


class QuietComboBox(QComboBox):
    """Keep the original dropdown hit region, selection model and keyboard access."""

    def __init__(self,parent=None):
        super().__init__(parent)
        self.setProperty("quietArrow", True)

    def paintEvent(self,event):  # noqa: N802
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        control = QStyle.ComplexControl.CC_ComboBox
        label = self.style().subControlRect(control, option, QStyle.SubControl.SC_ComboBoxEditField, self)
        width = label.width()
        if not option.currentIcon.isNull():
            width -= self.iconSize().width()+4
        option.currentText = self.fontMetrics().elidedText(
            option.currentText, Qt.TextElideMode.ElideRight, max(0,width))
        p = QStylePainter(self)
        p.drawComplexControl(control, option)
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
        rect = self.style().subControlRect(control, option, QStyle.SubControl.SC_ComboBoxArrow, self)
        _chevron(p,rect,enabled=self.isEnabled())
        p.end()


class QuietCheckBox(QCheckBox):
    """Native checkable control, with a quiet, theme-aware checkmark."""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setProperty("quietCheck", True)

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = colors()
        p.setPen(QPen(QColor(c["accent" if self.isEnabled() else "disabled"]), 1.7,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        x, y = rect.center().x()+.5, rect.center().y()+.5
        path = QPainterPath(QPointF(x-4, y))
        path.lineTo(QPointF(x-1, y+3))
        path.lineTo(QPointF(x+4, y-3))
        p.drawPath(path)
        p.end()


class QuietCalendar(QCalendarWidget):
    """Existing Qt date selection, with thematic navigation and day colors."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("search_calendar")
        self.refresh_appearance()

    def refresh_appearance(self):
        for name, glyph in (("qt_calendar_prevmonth", "previous"),
                            ("qt_calendar_nextmonth", "next")):
            button = self.findChild(QToolButton, name)
            if button is not None:
                button.setIcon(command_icon(glyph))
        for day in (Qt.DayOfWeek.Saturday, Qt.DayOfWeek.Sunday):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(colors()["muted"]))
            self.setWeekdayTextFormat(day, fmt)


class QuietDateEdit(QDateEdit):
    """Theme the native calendar popup arrow without changing its hit target."""

    def __init__(self, date, parent=None):
        super().__init__(date, parent)
        self.setProperty("quietDate", True)
        self.setCalendarPopup(True)
        self.setCalendarWidget(QuietCalendar(self))

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        if not self.calendarPopup():
            return
        p = QPainter(self)
        # Same 24 logical px right-hand subcontrol as the scoped QSS.
        _chevron(p, QRect(self.width()-24, 0, 24, self.height()), enabled=self.isEnabled())
        p.end()


class QuietSpinBox(QSpinBox):
    """Only paint the arrows, leaving step buttons, editor and range native."""

    def __init__(self,parent=None):
        super().__init__(parent)
        self.setProperty("quietArrow", True)

    def paintEvent(self,event):  # noqa: N802
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        control = QStyle.ComplexControl.CC_SpinBox
        p = QStylePainter(self)
        p.drawComplexControl(control, option)
        for sub, flag, down in (
            (QStyle.SubControl.SC_SpinBoxUp, QAbstractSpinBox.StepEnabledFlag.StepUpEnabled, False),
            (QStyle.SubControl.SC_SpinBoxDown, QAbstractSpinBox.StepEnabledFlag.StepDownEnabled, True),
        ):
            rect = self.style().subControlRect(control, option, sub, self)
            _chevron(p,rect,down,self.isEnabled() and bool(option.stepEnabled & flag))
        p.end()
