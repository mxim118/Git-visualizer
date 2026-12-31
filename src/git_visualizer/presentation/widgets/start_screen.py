"""Repository launcher. Path rows display settings data; Git stays in controllers."""
from __future__ import annotations
from git_visualizer.localization import tr

from bisect import bisect_right
from collections.abc import Sequence
from math import cos, sin, pi, ceil
from pathlib import PureWindowsPath

from git_visualizer.presentation.widgets.action_menu import ActionMenu
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel
from PySide6.QtCore import QElapsedTimer, QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal, QSignalBlocker
from PySide6.QtGui import (
    QAction, QBrush, QColor, QFont, QFontMetrics, QIcon, QKeySequence,
    QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRadialGradient, QRegion,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QPushButton, QScrollArea, QSizePolicy,
    QStyledItemDelegate, QStyle, QTabWidget, QToolButton, QToolTip, QVBoxLayout, QWidget,
)

from git_visualizer.application.services.git_environment_service import GitEnvironment
from git_visualizer.domain.models.favorite_repository import FavoriteRepository
from git_visualizer.presentation.error_texts import GIT_INSTALL_URL
from git_visualizer.presentation.settings import normalize_path_key
from git_visualizer.presentation.theme import colors, toned_style

_ROLE = Qt.ItemDataRole.UserRole
_STAR_ROLE = int(_ROLE) + 1
_WARN_ROLE = int(_ROLE) + 2
_MAX_ROWS = 5


def _display(value: str) -> str:
    return "".join(char if char.isprintable() else "�" for char in value)


def _repository_label(path: str) -> str:
    return _display(PureWindowsPath(path).name or path)


def _folder(painter, x, y, color):
    painter.setPen(QPen(QColor(color), 1.5))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath(QPointF(x, y+3))
    path.lineTo(x, y-5)
    path.lineTo(x+5,y-5)
    path.lineTo(x+8,y-2)
    path.lineTo(x+15,y-2)
    path.lineTo(x+15,y+6)
    path.lineTo(x,y+6)
    path.closeSubpath()
    painter.drawPath(path)


class _RepositoryRow(QStyledItemDelegate):
    """Fixed-height rows, real name + bounded path, trailing favorite and open affordances."""

    def sizeHint(self, option, index):
        return QSize(1, max(38, QFontMetrics(option.font).height()+15))

    def paint(self, painter, option, index):
        payload = index.data(_ROLE)
        if payload is None:
            return super().paint(painter, option, index)
        path = payload.path if isinstance(payload, FavoriteRepository) else payload
        favorite = index.data(_STAR_ROLE)
        warning = index.data(_WARN_ROLE)
        c = colors()
        r = QRectF(option.rect)
        left = r.left()
        y = r.center().y()
        name_x = left + 40
        path_x = left + max(130, r.width()*0.265)
        star_x = r.right()-43
        arrow_x = r.right()-12
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus):
            painter.fillRect(r, QColor(c["hover"]))
        painter.setPen(QPen(QColor(c["line"]),1))
        painter.drawLine(QPointF(left+3,r.bottom()-1),QPointF(r.right()-3,r.bottom()-1))
        _folder(painter,left+10,y,c["accent"] if favorite else c["muted"])
        painter.setPen(QColor(c["warning"] if warning else c["text"]))
        painter.setFont(option.font)
        label = (tr('Недоступно · ') if warning else "") + _repository_label(path)
        painter.drawText(QRectF(name_x,r.top(),max(1,path_x-name_x-10),r.height()),
                         Qt.AlignmentFlag.AlignVCenter,
                         painter.fontMetrics().elidedText(label,Qt.TextElideMode.ElideRight,int(max(1,path_x-name_x-10))))
        path_font = QFont("Consolas")
        path_font.setPixelSize(13)
        painter.setFont(path_font)
        painter.setPen(QColor(c["muted"]))
        span = max(1, int(star_x-path_x-14))
        painter.drawText(QRectF(path_x,r.top(),span,r.height()), Qt.AlignmentFlag.AlignVCenter,
                         painter.fontMetrics().elidedText(_display(path), Qt.TextElideMode.ElideMiddle,span))
        # Draw vector icons rather than depend on platform emoji glyphs.
        star = QPolygonF([QPointF(star_x+cos(-pi/2+i*pi/5)*(7 if i%2==0 else 3.2),
                                  y+sin(-pi/2+i*pi/5)*(7 if i%2==0 else 3.2)) for i in range(10)])
        star_color = QColor(c["accent"] if favorite else c["muted"])
        painter.setPen(QPen(star_color,1.3))
        painter.setBrush(star_color if favorite else Qt.BrushStyle.NoBrush)
        painter.drawPolygon(star)
        painter.setPen(QPen(QColor(c["muted"]),1.6))
        painter.drawLine(QPointF(arrow_x-3,y-4),QPointF(arrow_x+1,y))
        painter.drawLine(QPointF(arrow_x+1,y),QPointF(arrow_x-3,y+4))
        painter.restore()


class RepositoryList(QListWidget):
    """The same repository rows and star interactions on Start and in the chooser."""
    trailing_open = Signal(object)
    favorite_remove = Signal(object)
    favorite_add = Signal(str)

    def __init__(self, parent, *, compact=True):
        super().__init__(parent)
        self.setItemDelegate(_RepositoryRow(self))
        self._pressed_star = None
        self.setAccessibleDescription(tr('Пробел добавляет или убирает выбранный репозиторий из избранных. Enter открывает его.'))
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed if compact else QSizePolicy.Policy.Expanding)

    def set_recent_paths(self, paths, favorites_by_path):
        selected = self.currentItem().data(_ROLE) if self.currentItem() else None
        with QSignalBlocker(self):
            self.clear()
            for path in paths:
                item = QListWidgetItem(_repository_label(path))
                item.setData(_ROLE,path)
                item.setData(_STAR_ROLE,favorites_by_path.get(normalize_path_key(path)))
                item.setData(Qt.ItemDataRole.AccessibleDescriptionRole,_display(path))
                self.addItem(item)
                if path == selected:
                    self.setCurrentItem(item)
            if paths and self.currentItem() is None:
                self.setCurrentRow(0)

    def set_recent_favorites(self, favorites_by_path):
        for i in range(self.count()):
            item = self.item(i)
            item.setData(_STAR_ROLE,favorites_by_path.get(normalize_path_key(item.data(_ROLE))))

    def set_favorite_entries(self, entries, unavailable):
        selected = self.currentItem().data(_ROLE) if self.currentItem() else None
        with QSignalBlocker(self):
            self.clear()
            for entry in entries:
                reason = unavailable.get(entry)
                if entry.location is None or not entry.openable_path:
                    reason = reason or tr('Идентичность не подтверждена.')
                path = _display(entry.path)
                item = QListWidgetItem((tr('Недоступно — ') if reason else "")+_repository_label(path))
                item.setData(_ROLE,entry)
                item.setData(_STAR_ROLE,entry)
                item.setData(_WARN_ROLE,bool(reason))
                item.setData(Qt.ItemDataRole.AccessibleDescriptionRole,path)
                if reason:
                    item.setToolTip(reason)
                self.addItem(item)
                if entry == selected:
                    self.setCurrentItem(item)
            if entries and self.currentItem() is None:
                self.setCurrentRow(0)

    def refresh_appearance(self):
        self.setStyleSheet("QListView {font-size: 16px; background: transparent; border: 0;}")
        self.viewport().update()

    def show_history_menu(self, pos, *, favorites, remove):
        item = self.itemAt(pos)
        if not self.isEnabled() or item is None:
            return
        self.setCurrentItem(item)
        menu = ActionMenu(self)
        payload = item.data(_ROLE)
        entry = item.data(_STAR_ROLE)
        open_action = menu.command(tr('Открыть'), glyph="open")
        remove_action = menu.command(tr('Убрать из избранных') if favorites else tr('Убрать из недавних'),
                                     glyph="star" if favorites else "history")
        toggle_action = None
        if not favorites:
            toggle_action = menu.command(tr('Убрать из избранных') if isinstance(entry,FavoriteRepository)
                                         else tr('Добавить в избранные'), glyph="star")
        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        menu.deleteLater()
        # A background identity scan can replace rows during the nested menu
        # loop. Never dereference the old item or act on a different row.
        current = self.currentItem()
        if chosen is None or not self.isEnabled() or current is None or current.data(_ROLE) != payload:
            return
        if chosen is open_action:
            self.itemActivated.emit(current)
        elif chosen is remove_action:
            remove()
        elif chosen is toggle_action and current.data(_STAR_ROLE) == entry:
            self.toggle_star(current)

    def _star_item(self, point):
        item = self.itemAt(point)
        if item is not None and 25 < self.visualItemRect(item).right()-point.x() < 61:
            return item
        return None

    def toggle_star(self, item):
        if not self.isEnabled() or item is None:
            return
        entry = item.data(_STAR_ROLE)
        payload = item.data(_ROLE)
        if isinstance(entry, FavoriteRepository):
            self.favorite_remove.emit(entry)
        elif isinstance(payload, str):
            self.favorite_add.emit(payload)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.ToolTip:
            item = self._star_item(event.pos())
            if item is not None:
                title = tr('Убрать из избранных') if item.data(_STAR_ROLE) else tr('Добавить в избранные')
                QToolTip.showText(event.globalPos(), title+tr(' (Пробел)'), self.viewport())
                return True
        return super().viewportEvent(event)

    def mousePressEvent(self, event):
        self._pressed_star = None
        item = self._star_item(event.position().toPoint())
        if self.isEnabled() and item is not None and event.button() == Qt.MouseButton.LeftButton:
            self.setCurrentItem(item)
            # Keep immutable data, not a row which a background scan might replace.
            self._pressed_star = (item.data(_ROLE), item.data(_STAR_ROLE))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button()==Qt.MouseButton.LeftButton and self._star_item(event.position().toPoint()) is not None:
            # A double click on the star must not activate/open the repository or
            # immediately undo the first click when the asynchronous check finishes.
            self._pressed_star = None
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event):
        point = event.position().toPoint()
        star = self._star_item(point)
        pressed, self._pressed_star = self._pressed_star, None
        if event.button()==Qt.MouseButton.LeftButton and (pressed is not None or star is not None):
            if star is not None and pressed == (star.data(_ROLE), star.data(_STAR_ROLE)):
                self.toggle_star(star)
            event.accept()
            return
        item = self.itemAt(point)
        super().mouseReleaseEvent(event)
        if self.isEnabled() and item is not None and event.button()==Qt.MouseButton.LeftButton:
            if self.visualItemRect(item).right()-point.x() < 23:
                self.trailing_open.emit(item)

    def keyPressEvent(self, event):
        if event.key()==Qt.Key.Key_Space and event.modifiers()==Qt.KeyboardModifier.NoModifier:
            if not event.isAutoRepeat():
                self.toggle_star(self.currentItem())
            event.accept()
            return
        super().keyPressEvent(event)


def style_repository_history_tabs(tabs, *, compact=False):
    c = colors()
    tabs.setStyleSheet("QTabWidget::pane { border:0; } QTabBar::tab { background: transparent; color: %s; font-size: %dpx; padding: 7px 16px 7px 2px; margin-right:12px; } QTabBar::tab:selected {font-weight:600; color:%s;} QTabBar::tab:disabled {color:%s;} QListView {background: transparent; border:0;}" %
                       (c["muted"],16 if compact else 18,c["text"],c["disabled"]))


class _ElidedLabel(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.full_text = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)

    def set_full_text(self, text):
        self.full_text = text
        self.setToolTip(text)
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        super().setText(self.fontMetrics().elidedText(self.full_text,Qt.TextElideMode.ElideMiddle,max(0,self.width()-2)))


def _pixmap(width, height, dpr):
    # Allocate physical pixels once and paint in logical coordinates.
    pix=QPixmap(max(1,ceil(width*dpr)),max(1,ceil(height*dpr)))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)
    return pix


class _StartCard(QFrame):
    """Continuous and cached low-contrast grid behind both card regions."""

    def __init__(self,parent):
        super().__init__(parent)
        self._grid_key=None
        self._grid=None

    def grid_pixmap(self):
        palette=colors()
        key=(self.width(),self.height(),self.devicePixelRatioF(),palette["line"])
        if key==self._grid_key and self._grid is not None:
            return self._grid
        self._grid_key=key
        self._grid=_pixmap(self.width(),self.height(),key[2])
        p=QPainter(self._grid)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip=QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()).adjusted(2,2,-2,-2),7,7)
        p.setClipPath(clip)
        p.setPen(Qt.PenStyle.NoPen)
        width=max(1,self.width())
        dot=QColor(palette["line"])
        for x in range(8,width-4,12):
            t=x/width
            dot.setAlpha(round(5+143*t*t))
            p.setBrush(dot)
            for y in range(8,self.height()-4,12):
                p.drawEllipse(QPointF(x,y),1,1)
        p.end()
        return self._grid

    def paintEvent(self,event):
        super().paintEvent(event)
        p=QPainter(self)
        p.drawPixmap(0,0,self.grid_pixmap())
        p.end()


def _smoothstep(value):
    t=min(1.,max(0.,value))
    return t*t*(3.-2.*t)


class _StartGraph(QWidget):
    """Cached launcher illustration with elapsed-time, softly fading pulses."""

    def __init__(self,parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        # Its opaque cache includes the matching slice of the card backdrop,
        # so each animation tick need not repaint text, buttons or grid.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        self.setMinimumSize(125,94)
        self._loading=False
        self._clock=QElapsedTimer()
        self._timer=QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._advance)
        self._cache_key=None
        self._static=None
        self._routes=[]
        self._particles=[]
        self._head=None
        self._tail=None

    def set_loading(self,loading):
        if self._loading!=loading:
            self._loading=loading
            if loading:
                self._clock.start()
            else:
                self._particles=[]
        if loading and self.isVisible():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def showEvent(self,event):
        super().showEvent(event)
        self.set_loading(self._loading)

    def hideEvent(self,event):
        self._timer.stop()
        super().hideEvent(event)

    @staticmethod
    def _sprite(size,dpr,highlight,accent,head):
        pix=_pixmap(size,size,dpr)
        p=QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        center=QPointF(size/2,size/2)
        gradient=QRadialGradient(center,size/2)
        for position,color,alpha in ((0,highlight,205 if head else 116),
                                     (.17,highlight,154 if head else 85),
                                     (.38,accent,65 if head else 37),
                                     (.7,accent,16),(1,accent,0)):
            shade=QColor(color)
            shade.setAlpha(alpha)
            gradient.setColorAt(position,shade)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(gradient)
        p.drawEllipse(center,size/2,size/2)
        p.end()
        return pix

    @staticmethod
    def _sample(path):
        # Flatten once per size/theme, not in paintEvent or each animation tick.
        length=path.length()
        count=max(1,round(length/2))
        points=[path.pointAtPercent(path.percentAtLength(length*i/count)) for i in range(count+1)]
        return [point.x() for point in points],points

    @staticmethod
    def _point(route,x):
        xs,points=route
        index=min(len(points)-2,max(0,bisect_right(xs,x)-1))
        gap=xs[index+1]-xs[index]
        u=min(1.,max(0.,(x-xs[index])/gap)) if gap>0 else 0.
        return QPointF(x,points[index].y()*(1-u)+points[index+1].y()*u)

    def _ensure_cache(self):
        card=self.parentWidget()
        c=colors()
        dpr=self.devicePixelRatioF()
        key=(self.width(),self.height(),self.x(),self.y(),card.width(),card.height(),dpr,c["canvas"],c["accent"])
        if key==self._cache_key and self._static is not None:
            return
        self._cache_key=key
        self._particles=[]
        self._static=_pixmap(self.width(),self.height(),dpr)
        self._static.fill(QColor(c["raised"]))
        p=QPainter(self._static)
        # Same absolute grid coordinates and gradient as the entire card.
        p.drawPixmap(-self.x(),-self.y(),card.grid_pixmap())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        span=max(1,min(285,self.width()-30))
        x=(self.width()-span)/2
        y=self.height()*.64
        dy=min(47,self.height()*.33)
        pts=[QPointF(x,y),QPointF(x+.24*span,y),QPointF(x+.46*span,y-dy),
             QPointF(x+.79*span,y-dy),QPointF(x+.72*span,y),QPointF(x+span,y)]
        accent=QColor(c["accent"])
        highlight=QColor(c["accent_highlight"])
        branch=QPainterPath(pts[1])
        gap=pts[2].x()-pts[1].x()
        branch.cubicTo(QPointF(pts[1].x()+gap*.58,pts[1].y()),
                       QPointF(pts[2].x()-gap*.58,pts[2].y()),pts[2])
        branch.lineTo(pts[3])
        tint=QLinearGradient(pts[0],pts[5])
        tint.setColorAt(0,accent);tint.setColorAt(.55,highlight);tint.setColorAt(1,accent)
        p.setPen(QPen(QBrush(tint),2.2,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap))
        p.drawLine(pts[0],pts[5]);p.drawPath(branch)
        for i,point in enumerate(pts):
            if i in (2,4):
                glow=QRadialGradient(point,14)
                shade=QColor(highlight);shade.setAlpha(85);glow.setColorAt(0,shade)
                shade.setAlpha(0);glow.setColorAt(1,shade)
                p.setPen(Qt.PenStyle.NoPen);p.setBrush(glow);p.drawEllipse(point,14,14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(highlight if i in (2,4) else accent)
            p.drawEllipse(point,4.7 if i in (2,4) else 4,4.7 if i in (2,4) else 4)
        p.end()
        spine=QPainterPath(pts[0]);spine.lineTo(pts[5])
        fork=QPainterPath(pts[0]);fork.lineTo(pts[1]);fork.connectPath(branch)
        self._routes=[self._sample(spine),self._sample(fork)]
        self._head=self._sprite(34,dpr,highlight.lighter(110),accent,True)
        self._tail=self._sprite(19,dpr,highlight,accent,False)

    def _frame(self):
        if not self._loading or not self._clock.isValid() or not self._routes:
            return []
        left=self._routes[0][0][0]
        right=self._routes[0][0][-1]
        phase=(self._clock.nsecsElapsed()%2_300_000_000)/2_300_000_000
        # One horizontal wavefront, shared by every branch. The blank part
        # of the cycle is longer than the entire tail: a completed pulse
        # becomes completely invisible before another starts at the left.
        period=right-left+66
        front=left+phase*period-16
        particles=[]
        seen=set()
        for i in range(6,-1,-1):
            x=front-i*5.
            for route in self._routes:
                xs=route[0]
                if not xs[0]<=x<=xs[-1]:
                    continue
                point=self._point(route,x)
                marker=(round(x*2),round(point.y()*2),i)
                if marker in seen:
                    continue
                seen.add(marker)
                fade=_smoothstep(min((x-xs[0])/23,(xs[-1]-x)/23))
                if i:
                    fade*=.43*((7-i)/7)**1.5
                if fade>.003:
                    particles.append((point,self._tail if i else self._head,fade))
        return particles

    @staticmethod
    def _region(particles):
        region=QRegion()
        for point,pix,_ in particles:
            w=pix.width()/pix.devicePixelRatio()
            h=pix.height()/pix.devicePixelRatio()
            region=region.united(QRegion(QRectF(point.x()-w/2-2,point.y()-h/2-2,w+4,h+4).toAlignedRect()))
        return region

    def _advance(self):
        if not self._loading or not self.isVisible():
            self._timer.stop()
            return
        previous=self._cache_key
        self._ensure_cache()
        frame=self._frame()
        dirty=self._region(self._particles).united(self._region(frame))
        self._particles=frame
        if previous!=self._cache_key:
            self.update()
        elif not dirty.isEmpty():
            self.update(dirty)

    def paintEvent(self,event):
        self._ensure_cache()
        p=QPainter(self)
        # Fill the clipped logical area first: with fractional Windows DPI a
        # rounded pixmap edge otherwise leaves a one-pixel unpainted seam.
        p.fillRect(event.rect(),QColor(colors()["raised"]))
        p.drawPixmap(0,0,self._static)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        for point,pix,opacity in self._particles:
            p.setOpacity(opacity)
            p.drawPixmap(QPointF(point.x()-pix.width()/pix.devicePixelRatio()/2,
                                point.y()-pix.height()/pix.devicePixelRatio()/2),pix)
        p.end()


class StartScreen(QWidget):
    open_repository_requested = Signal()
    create_repository_requested = Signal()
    clone_repository_requested = Signal()
    recent_repository_requested = Signal(str)
    recent_remove_requested = Signal(str)
    favorite_repository_requested = Signal(object)
    favorite_remove_requested = Signal(object)
    favorite_add_requested = Signal(str)
    settings_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("start_screen")
        self._last_path = None
        self._favorites_by_path = {}
        self._has_recent = False
        self._has_favorites = False

        self._content = QWidget()
        self._content.setMaximumWidth(1050)
        title = QLabel(tr('Репозитории'),self._content)
        title.setObjectName("start_screen_title")
        title.setProperty("typographyRole", "heading")
        title.setStyleSheet("font-size: 36px; font-weight: 600;")
        self.open_button = QPushButton(tr('Открыть папку'),self._content)
        self.open_button.setObjectName("open_repository_button")
        self.open_button.setMinimumHeight(40)
        self.open_button.setMinimumWidth(166)
        self.open_button.clicked.connect(self.open_repository_requested)
        self.more_button = QToolButton(self._content)
        self.more_button.setObjectName("start_more")
        self.more_button.setText("")
        self.more_button.setAccessibleName(tr('Другие действия'))
        self.more_button.setFixedSize(45,40)
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_menu = ActionMenu(self.more_button)
        self.more_button.setMenu(self.more_menu)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(title,1)
        top.addWidget(self.open_button)
        top.addWidget(self.more_button)

        self._card = _StartCard(self._content)
        self._card.setObjectName("start_screen_card")
        self._card.setMinimumHeight(190)
        self._card.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self._last_caption = QLabel(tr('Последний проект'),self._card)
        toned_style(self._last_caption,"color: #64748b; font-size: 15px;")
        self._last_name = _ElidedLabel(self._card)
        self._last_name.setProperty("typographyRole", "heading")
        self._last_name.setStyleSheet("font-size: 29px; font-weight: 600;")
        self._last_location = _ElidedLabel(self._card)
        self._last_location.setObjectName("last_project_path")
        toned_style(self._last_location,"color: #64748b; font-family: Consolas; font-size: 16px;")
        self.last_project = QPushButton(tr('Продолжить ↗'),self._card)
        self.last_project.setObjectName("last_project")
        self.last_project.clicked.connect(self._resume_project)
        self.last_project.setAccessibleName(tr('Продолжить последний проект'))
        self._empty_title = QLabel(tr('Откройте репозиторий'), self._card)
        self._empty_title.setObjectName("start_screen_subtitle")
        self._empty_title.setProperty("typographyRole", "heading")
        self._empty_title.setStyleSheet("font-size: 26px; font-weight: 600;")
        self._empty_title.setWordWrap(True)
        self.empty_open_button = QPushButton(tr('Выбрать папку…'),self._card)
        self.empty_open_button.setProperty("primary",True)
        self.empty_open_button.clicked.connect(self.open_repository_requested)
        self.create_button = QPushButton(tr('Создать…'),self._card)
        self.create_button.setObjectName("create_repository_button")
        self.create_button.clicked.connect(self.create_repository_requested)
        self.clone_button = QPushButton(tr('Клонировать…'),self._card)
        self.clone_button.setObjectName("clone_repository_button")
        self.clone_button.clicked.connect(self.clone_repository_requested)
        self.settings_button = QPushButton(tr('Настройки…'),self)
        self.settings_button.setObjectName("settings_button")
        self.settings_button.clicked.connect(self.settings_requested)
        self.settings_button.hide()
        self._more_actions = [
            (self.more_menu.command(tr('Клонировать репозиторий…'),self.clone_button.click,glyph="clone"),self.clone_button),
            (self.more_menu.command(tr('Создать репозиторий…'),self.create_button.click,glyph="create"),self.create_button),
            (self.more_menu.command(tr('Настройки…'),self.settings_button.click,glyph="settings"),self.settings_button),
        ]
        self.more_menu.aboutToShow.connect(self._sync_menu)
        self._last_box = QWidget(self._card)
        info = QVBoxLayout(self._last_box)
        info.setContentsMargins(0,0,0,0)
        info.setSpacing(4)
        info.addWidget(self._last_caption)
        info.addWidget(self._last_name)
        info.addWidget(self._last_location)
        info.addWidget(self.last_project,0,Qt.AlignmentFlag.AlignLeft)
        self._empty_box = QWidget(self._card)
        empty = QVBoxLayout(self._empty_box)
        empty.setContentsMargins(0,0,0,0)
        empty.setSpacing(12)
        empty.addWidget(self._empty_title)
        row = QHBoxLayout()
        row.setSpacing(9)
        for button in (self.empty_open_button,self.clone_button,self.create_button):
            row.addWidget(button)
        row.addStretch(1)
        empty.addLayout(row)
        content = QVBoxLayout()
        content.setContentsMargins(0,0,0,0)
        content.addStretch()
        content.addWidget(self._last_box)
        content.addWidget(self._empty_box)
        content.addStretch()
        self._graph = _StartGraph(self._card)
        card_layout = QHBoxLayout(self._card)
        card_layout.setContentsMargins(20,18,16,18)
        card_layout.setSpacing(14)
        card_layout.addLayout(content,6)
        card_layout.addWidget(self._graph,4)

        self.recent_section,self.recent_list = self._make_section(False)
        self.favorite_section,self.favorite_list = self._make_section(True)
        self.lists = QTabWidget(self._content)
        self.lists.setObjectName("start_history_tabs")
        self.lists.addTab(self.recent_section,tr('Недавние'))
        self.lists.addTab(self.favorite_section,tr('Избранные'))
        self.lists.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.lists.currentChanged.connect(lambda _: self._update_list_heights())
        self.git_status_label = QLabel(tr('Проверка Git…'),self._content)
        self.git_status_label.setObjectName("git_status_label")
        self.git_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.git_status_label.setWordWrap(True)
        self.git_status_label.hide()
        self._busy_label = ShimmerLabel(tr('Проверка репозитория…'),self._content)
        self._busy_label.hide()
        toned_style(self._busy_label,"color: #64748b;")

        area = QVBoxLayout(self._content)
        area.setContentsMargins(0,0,0,0)
        area.setSpacing(20)
        area.addLayout(top)
        area.addWidget(self._card)
        area.addWidget(self.lists)
        area.addWidget(self.git_status_label)
        area.addWidget(self._busy_label)
        area.addStretch(1)
        scroll = QScrollArea(self)
        scroll.setObjectName("start_scroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        shell = QWidget()
        self._shell_layout = QVBoxLayout(shell)
        self._shell_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self._shell_layout.addWidget(self._content)
        scroll.setWidget(shell)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0,0,0,0)
        outer.addWidget(scroll)
        self.refresh_appearance()
        self._update_layout()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        margin = max(18,int(self.width()*0.105))
        if self.width()<780:
            margin = max(18,int(self.width()*0.065))
        self._shell_layout.setContentsMargins(margin,max(32,int(self.height()*0.09)),margin,24)
        self._content.setMinimumWidth(max(1,min(1050,self.width()-2*margin-6)))
        self._graph.setVisible(self.width()>=650)
        self._card.setMinimumHeight(max(170,min(235,int(self.height()*0.30))))

    def refresh_appearance(self):
        c = colors()
        p = QPixmap(22,18)
        p.fill(Qt.GlobalColor.transparent)
        qp = QPainter(p)
        qp.setRenderHint(QPainter.RenderHint.Antialiasing)
        _folder(qp,3,9,c["accent"])
        qp.end()
        self.open_button.setIcon(QIcon(p))
        self.open_button.setStyleSheet("QPushButton {font-size:15px; padding: 8px 13px; color:%s;} QPushButton:disabled {color:%s;}"%(c["accent"],c["disabled"]))
        dots = QPixmap(26,18)
        dots.fill(Qt.GlobalColor.transparent)
        qp = QPainter(dots)
        qp.setRenderHint(QPainter.RenderHint.Antialiasing)
        qp.setPen(Qt.PenStyle.NoPen)
        qp.setBrush(QColor(c["accent"]))
        for x in (6,13,20):
            qp.drawEllipse(QPointF(x,9),1.8,1.8)
        qp.end()
        self.more_button.setIcon(QIcon(dots))
        self.more_button.setIconSize(QSize(26,18))
        self.more_button.setStyleSheet("QToolButton {padding:0;} QToolButton::menu-indicator {image:none;width:0;}")
        self._card.setStyleSheet("#start_screen_card { background: %s; border: 1px solid %s; border-radius: 9px; }"%(c["raised"],c["line"]))
        for b in (self.last_project,self.clone_button,self.create_button):
            b.setStyleSheet("QPushButton { background: transparent; border: 0; color: %s; font-size: 15px; font-weight: 500; padding: 5px 3px; } QPushButton:enabled:hover, QPushButton:enabled:focus { background: %s; border-radius: 5px; } QPushButton:disabled {color: %s;}"%(c["accent"],c["hover"],c["disabled"]))
        self.empty_open_button.setStyleSheet("QPushButton {background: %s; border: 0; color: %s; font-size: 14px; font-weight: 500; padding: 7px 10px; border-radius: 6px;} QPushButton:enabled:hover, QPushButton:enabled:focus {background: %s;} QPushButton:disabled {color: %s;}"%(c["selected"],c["text"],c["hover"],c["disabled"]))
        style_repository_history_tabs(self.lists)
        self._card.update()
        self._graph.update()
        for listing in (self.recent_list,self.favorite_list):
            listing.refresh_appearance()
        self._update_list_heights()

    def _sync_menu(self):
        for action, button in self._more_actions:
            action.setEnabled(button.isEnabled())

    def _resume_project(self):
        if self._last_path and self.open_button.isEnabled():
            self.recent_repository_requested.emit(self._last_path)

    def set_open_enabled(self, enabled):
        for button in (self.open_button,self.last_project,self.empty_open_button,self.create_button,self.clone_button):
            button.setEnabled(enabled)
        self.recent_list.setEnabled(enabled)
        self.favorite_list.setEnabled(enabled)
        self._sync_menu()
        self._update_actions(False)
        self._update_actions(True)

    def set_opening(self, opening):
        """Progress belongs only to an actual repository opening, not a row probe."""
        if opening and not self._busy_label.loading:
            self._busy_label.start_loading(tr('Проверка репозитория…'),tr('Проверяем репозиторий'),tr('Ждём ответ Git'))
        elif not opening:
            self._busy_label.setText(tr('Проверка репозитория…'))
        self._busy_label.setVisible(opening)
        self._graph.set_loading(opening)

    def set_opening_stage(self, status, *phases):
        if self._busy_label.loading:
            self._busy_label.start_loading(status,status,*phases)

    def _update_layout(self):
        self._last_box.setVisible(self._has_recent)
        self._empty_box.setVisible(not self._has_recent)
        self.last_project.setVisible(self._has_recent)
        self.recent_section.setVisible(self._has_recent and self.lists.currentIndex()==0)
        self.lists.setVisible(self._has_recent or self._has_favorites)
        self.lists.setTabEnabled(0,self._has_recent)
        self.lists.setTabEnabled(1,self._has_recent or self._has_favorites)
        if not self._has_recent:
            self.lists.setCurrentIndex(1)
        self._update_list_heights()
        # The card's graph has a useful size even with a long path; labels elide.
        self._content.updateGeometry()

    def _update_list_heights(self):
        row_height = max(38, self.recent_list.fontMetrics().height()+15)
        for listing in (self.recent_list,self.favorite_list):
            listing.setFixedHeight(max(1,min(listing.count(),_MAX_ROWS))*row_height+2)
        current = self.lists.currentWidget()
        if current is not None:
            self.lists.setFixedHeight(current.sizeHint().height()+self.lists.tabBar().sizeHint().height()+4)

    def _make_section(self, favorites):
        section = QWidget(self)
        section.setObjectName("favorite_section" if favorites else "recent_section")
        listing = RepositoryList(section)
        listing.setObjectName("favorite_repositories_list" if favorites else "recent_repositories_list")
        listing.setAccessibleName(tr('Избранные репозитории') if favorites else tr('Недавние репозитории'))
        activation = self._on_favorite_activated if favorites else self._on_recent_item_activated
        remove = self._remove_favorite if favorites else self._remove_recent
        listing.itemActivated.connect(activation)
        listing.trailing_open.connect(activation)
        listing.favorite_remove.connect(self.favorite_remove_requested)
        listing.favorite_add.connect(self.favorite_add_requested)
        listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        listing.customContextMenuRequested.connect(lambda pos: self._row_menu(listing,pos,favorites))
        delete = QAction(tr('Убрать запись из списка'),listing)
        delete.setShortcut(QKeySequence(Qt.Key.Key_Delete))
        delete.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        delete.setAutoRepeat(False)
        delete.triggered.connect(remove)
        listing.addAction(delete)
        remove_button = QPushButton(tr('Убрать'),section)
        remove_button.setObjectName("favorite_remove_button" if favorites else "recent_remove_button")
        remove_button.clicked.connect(remove)
        remove_button.hide()  # In the row context menu, not a second toolbar.
        listing.currentItemChanged.connect(lambda *_: self._update_actions(favorites))
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(0)
        if favorites:
            self.favorite_empty = QLabel(tr('Нажмите звезду рядом с репозиторием в недавних.'),section)
            self.favorite_empty.setWordWrap(True)
            toned_style(self.favorite_empty,"color:#64748b;")
            layout.addWidget(self.favorite_empty)
            self.favorite_remove_button,self.favorite_remove_action = remove_button,delete
            self.favorite_open_button = QPushButton(tr('Открыть'),section)
            self.favorite_open_button.clicked.connect(lambda: activation(listing.currentItem()))
            self.favorite_open_button.hide()
        else:
            self.recent_remove_button,self.recent_remove_action = remove_button,delete
        layout.addWidget(listing)
        return section,listing

    def _row_menu(self, listing, pos, favorites):
        listing.show_history_menu(pos, favorites=favorites,
                                  remove=self._remove_favorite if favorites else self._remove_recent)

    def _update_actions(self,favorites):
        listing = self.favorite_list if favorites else self.recent_list
        ready = listing.isEnabled() and listing.currentItem() is not None
        if favorites:
            self.favorite_remove_action.setEnabled(ready)
            self.favorite_remove_button.setEnabled(ready)
            self.favorite_open_button.setEnabled(ready)
        else:
            self.recent_remove_action.setEnabled(ready)
            self.recent_remove_button.setEnabled(ready)

    def set_recent_repositories(self, paths: Sequence[str]):
        paths = tuple(path for path in paths if path.strip())
        self._last_path = paths[0] if paths else None
        had_recent = self._has_recent
        self._has_recent = bool(paths)
        if self._last_path:
            self._last_name.set_full_text(_repository_label(self._last_path))
            self._last_location.set_full_text(_display(self._last_path))
            self.last_project.setToolTip(self._last_path)
        self.recent_list.set_recent_paths(paths,self._favorites_by_path)
        self._update_actions(False)
        self._update_layout()
        if paths and not had_recent and not self._has_favorites:
            self.lists.setCurrentIndex(0)

    def set_favorite_repositories(self, entries: Sequence[FavoriteRepository], unavailable=None):
        unavailable = unavailable or {}
        self._favorites_by_path = {normalize_path_key(entry.path):entry for entry in entries}
        self.recent_list.set_recent_favorites(self._favorites_by_path)
        self._has_favorites = bool(entries)
        self.favorite_list.set_favorite_entries(entries,unavailable)
        self.favorite_empty.setVisible(not entries)
        self.favorite_list.setVisible(bool(entries))
        self._update_actions(True)
        self._update_layout()

    @property
    def recent_repositories(self):
        return tuple(self.recent_list.item(i).data(_ROLE) for i in range(self.recent_list.count()))

    @property
    def favorite_repositories(self):
        return tuple(self.favorite_list.item(i).data(_ROLE) for i in range(self.favorite_list.count()))

    def _on_recent_item_activated(self,item):
        if self.recent_list.isEnabled() and item is not None:
            path = item.data(_ROLE)
            if isinstance(path,str) and path.strip():
                self.recent_repository_requested.emit(path)

    def _on_favorite_activated(self,item):
        if self.favorite_list.isEnabled() and item is not None:
            entry = item.data(_ROLE)
            if isinstance(entry,FavoriteRepository):
                self.favorite_repository_requested.emit(entry)

    def _remove_recent(self):
        item = self.recent_list.currentItem()
        if self.recent_list.isEnabled() and item is not None:
            self.recent_remove_requested.emit(item.data(_ROLE))

    def _remove_favorite(self):
        item = self.favorite_list.currentItem()
        if self.favorite_list.isEnabled() and item is not None:
            self.favorite_remove_requested.emit(item.data(_ROLE))

    def show_git_checking(self):
        self._set_git_status(tr('Проверка Git…'),"#64748b",False)

    def show_git_environment(self, environment: GitEnvironment):
        if environment.is_supported:
            self._set_git_status(tr('Git {0} — версия поддерживается.', environment.version_text),"#15803d",False)
        else:
            self._set_git_status(
                tr('Обнаружена версия Git {0}. Для работы требуется Git {1} или новее. Обновите Git: {2}', environment.version_text, environment.minimum_text, GIT_INSTALL_URL),
                "#b45309",True)

    def show_git_error(self,message):
        self._set_git_status(message,"#b91c1c",True)

    def _set_git_status(self,text,color,visible):
        # Healthy-version and progress text are not part of the launcher. Keep
        # actual missing/unsupported Git diagnostics visible as a warning.
        self.git_status_label.setText(text)
        toned_style(self.git_status_label,f"color: {color};")
        self.git_status_label.setVisible(visible)
