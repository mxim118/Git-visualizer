"""Compact drawn arrows over native Qt combo and spinbox subcontrols."""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractSpinBox, QComboBox, QSpinBox, QStyle,
                               QStyleOptionComboBox, QStyleOptionSpinBox, QStylePainter)

from git_visualizer.presentation.theme import colors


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
