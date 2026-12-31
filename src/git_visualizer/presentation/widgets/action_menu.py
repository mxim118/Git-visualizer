"""Shared presentation-only menu chrome and semantic outline icons.

QMenu/QAction still own geometry, input, enabled state, shortcuts and dispatch.
A danger marker is explicit at the call site; it never replaces authorization.
"""
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QStyle, QStyleOptionMenuItem

from git_visualizer.presentation.theme import colors
from git_visualizer.presentation.widgets.popup_chrome import (
    POPUP_RADIUS, fit_popup_to_work_area, prepare_popup_window,
)


# Normalized 16x16 strokes; no system-font glyphs or emoji.
_STROKES = {
    "open": (((1.5,12.5),(1.5,4),(6,4),(7.5,6),(14.5,6),(12.5,13),(1.5,13)),),
    "create": (((2,13),(2,4),(6,4),(8,6),(14,6),(14,13),(2,13)),((8,7.5),(8,11.5)),((6,9.5),(10,9.5))),
    "clone": (((5,2),(13,2),(13,10),(10,10)),((2,6),(10,6),(10,14),(2,14),(2,6))),
    "close": (((4,4),(12,12)),((12,4),(4,12))),
    "more": (),
    "chevron-right": (((6,4),(10,8),(6,12)),),
    "chevron-down": (((4,6),(8,10),(12,6)),),
    "next": (((4,8),(12,8),(8,4)),((12,8),(8,12))),
    "previous": (((12,8),(4,8),(8,4)),((4,8),(8,12))),
    "refresh": (((13,2.5),(13,6),(9.5,6)),((3,13.5),(3,10),(6.5,10))),
    "search": (((10.5,10.5),(14,14)),),
    "star": (((8,1.8),(10,5.9),(14.5,6.6),(11.3,9.8),(12,14.2),(8,12),(4,14.2),(4.7,9.8),(1.5,6.6),(6,5.9),(8,1.8)),),
    "worktree": (((8,3),(8,7),(3,7),(3,12)),((8,7),(13,7),(13,12))),
    "submodule": (((2,2),(14,2),(14,14),(2,14),(2,2)),((6,6),(10,6),(10,10),(6,10),(6,6))),
    "settings": (((3,2),(3,6)),((3,9),(3,14)),((8,2),(8,9)),((8,12),(8,14)),((13,2),(13,4)),((13,7),(13,14)),((1.5,6),(4.5,6),(4.5,9),(1.5,9),(1.5,6)),((6.5,9),(9.5,9),(9.5,12),(6.5,12),(6.5,9)),((11.5,4),(14.5,4),(14.5,7),(11.5,7),(11.5,4))),
    "file": (((3,1.8),(9.5,1.8),(13,5.5),(13,14),(3,14),(3,1.8)),((9.5,1.8),(9.5,5.5),(13,5.5))),
    "ignore": (((3,1.8),(9.5,1.8),(13,5.5),(13,14),(3,14),(3,1.8)),((9.5,1.8),(9.5,5.5),(13,5.5)),((5,11),(11,7))),
    "lfs": (((5,2),(12,2),(14,4),(14,11)),((2,5),(9,5),(11,7),(11,14),(2,14),(2,5)),((5,10),(8,10))),
    "journal": (((3,2),(13,2),(13,14),(3,14),(3,2)),((6,5),(11,5)),((6,8),(11,8)),((6,11),(11,11))),
    "graph": (((4,3),(4,13)),((4,8),(8,8),(12,4))),
    "switch": (((2,5),(14,5),(11,2)),((14,5),(11,8)),((14,11),(2,11),(5,8)),((2,11),(5,14))),
    "force": (((6,13),(6,3),(2,7)),((6,3),(10,7)),((12,4),(12,9))),
    "rebase": (((4,3),(4,13)),((4,8),(11,8),(11,3)),((8,5.5),(11,2.5),(14,5.5))),
    "copy": (((5,5),(13,5),(13,14),(5,14),(5,5)),((3,11),(2,11),(2,2),(10,2),(10,3))),
    "compare": (((2,4),(6,4),(6,12),(2,12),(2,4)),((10,4),(14,4),(14,12),(10,12),(10,4)),((7,8),(9,8))),
    "merge": (((4,3),(4,13)),((12,3),(12,6),(8,10),(4,10))),
    "link": (((6,11),(4,13),(2.5,11.5),(2.5,9),(6,5.5)),((10,5),(12,3),(13.5,4.5),(13.5,7),(10,10.5)),((5.5,10.5),(10.5,5.5))),
    "edit": (((3,10.5),(11,2.5),(13.5,5),(5.5,13),(2.5,13.5),(3,10.5)),((9.5,4),(12,6.5))),
    "trash": (((2,4),(14,4)),((6,4),(6,2),(10,2),(10,4)),((4,6),(5,14),(11,14),(12,6)),((7,7),(7,11.5)),((9,7),(9,11.5))),
    "tag": (((2,2),(8,2),(14,8),(8,14),(2,8),(2,2)),),
    "push": (((8,12),(8,2),(4,6)),((8,2),(12,6)),((3,12),(3,14),(13,14),(13,12))),
    "fetch": (((8,2),(8,10),(4,6)),((8,10),(12,6)),((3,11),(3,14),(13,14),(13,11))),
    "base": (((3,13),(8,3),(13,13)),((5,9),(11,9))),
    "tree": (((8,3),(8,7),(3,7),(3,12)),((8,7),(13,7),(13,12))),
    "reset": (((2,6),(6,6),(6,2)),((2,6),(6,2))),
    "bisect": (((3,2),(13,2),(13,14),(3,14),(3,2)),((3,8),(13,8)),((6,5),(10,5)),((8,3.5),(8,6.5))),
    "apply": (((4,3),(4,13)),((7,8),(10,11),(14,6))),
    "diff": (((3,2),(9.5,2),(13,5.5),(13,14),(3,14),(3,2)),((9.5,2),(9.5,5.5),(13,5.5)),((5.5,8),(10.5,8)),((8,6),(8,10)),((5.5,12),(10.5,12))),
    "history": (((8,4),(8,8),(11,9.5)),),
    "check": (((3,8),(6.5,11.5),(13,4)),),
    "identity": (((3,14),(3,12),(5,10),(11,10),(13,12),(13,14)),),
}
_CIRCLES = {
    "search": ((6.5,6.5,4.5),),
    "more": ((3,8,0.8),(8,8,0.8),(13,8,0.8)),
    "graph": ((4,3,1.7),(4,13,1.7),(12,4,1.7)),
    "worktree": ((8,3,1.5),(3,12,1.5),(13,12,1.5)),
    "tree": ((8,3,1.5),(3,12,1.5),(13,12,1.5)),
    "merge": ((4,3,1.5),(12,3,1.5),(4,13,1.5)),
    "tag": ((5,5,1),),
    "force": ((12,12,0.6),),
    "apply": ((4,3,1.5),(4,13,1.5)),
    "history": ((8,8,6),),
    "identity": ((8,5,3),),
}


def paint_icon(painter, glyph, rect, color):
    """Paint a vector icon into the same logical 16px column at every DPI."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(rect.x(), rect.y())
    painter.scale(rect.width()/16, rect.height()/16)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(color), 1.35, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    for points in _STROKES.get(glyph, _STROKES["file"]):
        path = QPainterPath(QPointF(*points[0]))
        for point in points[1:]:
            path.lineTo(QPointF(*point))
        painter.drawPath(path)
    for x, y, radius in _CIRCLES.get(glyph, ()):
        painter.drawEllipse(QPointF(x,y),radius,radius)
    if glyph == "refresh":
        painter.drawArc(QRectF(2,2,12,12), 20*16, 155*16)
        painter.drawArc(QRectF(2,2,12,12), 200*16, 155*16)
    elif glyph == "reset":
        painter.drawArc(QRectF(2,2,12,12), -125*16, 240*16)
    painter.restore()


@lru_cache(maxsize=128)
def _action_icon(glyph, foreground, disabled):
    icon = QIcon()
    for mode, color in ((QIcon.Mode.Normal,foreground),(QIcon.Mode.Disabled,disabled)):
        pm = QPixmap(32,32)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        paint_icon(p,glyph,QRectF(0,0,16,16),color)
        p.end()
        icon.addPixmap(pm,mode)
    return icon


def command_icon(glyph):
    c = colors()
    return _action_icon(glyph,c["text"],c["disabled"])


def style_menu_action(action, glyph, *, danger=False):
    """Attach an explicit presentation role; preserve action ownership/handlers."""
    action.setProperty("menuGlyph",glyph)
    action.setProperty("menuDanger",danger)
    _refresh_action_icon(action)
    return action


def _refresh_action_icon(action):
    glyph = action.property("menuGlyph")
    if not glyph:
        return
    c = colors()
    danger = bool(action.property("menuDanger"))
    foreground = c["danger" if danger else "text"]
    disabled = c["danger_disabled" if danger else "disabled"]
    key = f"{glyph}:{foreground}:{disabled}"
    if action.property("menuIconPalette") != key:
        action.setProperty("menuIconPalette",key)
        action.setIcon(_action_icon(glyph,foreground,disabled))
        action.setIconVisibleInMenu(True)


class ActionMenu(QMenu):
    """Native popup behavior with consistent vector-painted action rows."""

    def __init__(self, *args):
        super().__init__(*args)
        self.setProperty("gitActionMenu",True)
        prepare_popup_window(self, translucent=True)
        self.aboutToShow.connect(self.refresh_appearance)

    def command(self, *args, glyph, danger=False):
        action = super().addAction(*args)
        return style_menu_action(action,glyph,danger=danger)

    def attach(self, action, glyph, *, danger=False):
        style_menu_action(action,glyph,danger=danger)
        super().addAction(action)
        return action

    def refresh_appearance(self):
        for action in self.actions():
            _refresh_action_icon(action)
        self.update()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        fit_popup_to_work_area(self)

    def _panel_rect(self):
        # Reserve only a few logical pixels for a very short soft shadow; the
        # native menu geometry/hit tests still include the ordinary QSS padding.
        return QRectF(self.rect()).adjusted(3, 2, -3, -5)

    def paintEvent(self,event):
        c = colors()
        panel = self._panel_rect()
        # Clear the layered popup backing store on every repaint. The window
        # is truly transparent outside the drawn rounded surface, even where
        # it overlaps another widget or a differently colored window.
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(event.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        shadow = QColor(0, 0, 0, 7 if QColor(c["canvas"]).lightness() > 128 else 10)
        for spread in (2.5, 1.5, .5):
            r = panel.translated(0, 1.5).adjusted(-spread, -spread, spread, spread)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(shadow)
            p.drawRoundedRect(r, POPUP_RADIUS+spread, POPUP_RADIUS+spread)
        p.setPen(QPen(QColor(c["line"]), 1))
        p.setBrush(QColor(c["surface"]))
        p.drawRoundedRect(panel.adjusted(.5,.5,-.5,-.5), POPUP_RADIUS, POPUP_RADIUS)
        p.end()
        # Qt paints any native scrolling controls, using a transparent panel.
        # QAction geometry, dispatch, keyboard and hit tests stay intact.
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        try:
            visible = panel.toAlignedRect().adjusted(1,1,-1,-1)
            for action in self.actions():
                rect = self.actionGeometry(action)
                if not action.isVisible() or rect.isEmpty() or not visible.contains(rect):
                    continue
                r = QRectF(rect)
                p.fillRect(r,QColor(c["surface"]))
                if action.isSeparator():
                    p.setPen(QPen(QColor(c["line"]),1))
                    p.drawLine(QPointF(r.left()+6,r.center().y()),QPointF(r.right()-6,r.center().y()))
                    continue
                opt = QStyleOptionMenuItem()
                self.initStyleOption(opt,action)
                enabled = action.isEnabled()
                if enabled and self.activeAction() is action:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(c["selected"]))
                    p.drawRoundedRect(r.adjusted(2,1,-2,-1),5,5)
                danger = bool(action.property("menuDanger"))
                fg = c["danger" if enabled else "danger_disabled"] if danger else c["text" if enabled else "disabled"]
                glyph = action.property("menuGlyph") or "file"
                icon_rect = QRectF(r.left()+8,r.center().y()-8,16,16)
                paint_icon(p,"check" if action.isCheckable() and action.isChecked() else glyph,icon_rect,fg)
                p.setPen(QColor(fg))
                p.setFont(opt.font)
                title, _, shortcut = opt.text.partition("\t")
                end = r.right()-12
                if action.menu() is not None:
                    p.setPen(QPen(QColor(fg),1.25,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap))
                    x,y = end-5,r.center().y()
                    p.drawLine(QPointF(x-2,y-3),QPointF(x+1.5,y))
                    p.drawLine(QPointF(x+1.5,y),QPointF(x-2,y+3))
                    end -= 15
                if shortcut:
                    width = p.fontMetrics().horizontalAdvance(shortcut)+4
                    p.setPen(QColor(fg if danger else c["muted" if enabled else "disabled"]))
                    p.drawText(QRectF(end-width,r.top(),width,r.height()),
                               Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter,shortcut)
                    end -= width+16
                p.setPen(QColor(fg))
                label = QRectF(r.left()+34,r.top(),max(0,end-r.left()-34),r.height())
                text = p.fontMetrics().elidedText(title,Qt.TextElideMode.ElideRight,int(label.width()))
                flags = int(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
                flags |= int(Qt.TextFlag.TextShowMnemonic if self.style().styleHint(
                    QStyle.StyleHint.SH_UnderlineShortcut,opt,self) else Qt.TextFlag.TextHideMnemonic)
                p.drawText(label,flags,text)
        finally:
            p.end()
