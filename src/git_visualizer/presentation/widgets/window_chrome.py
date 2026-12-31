"""Compact Windows main-window controls; dialogs keep their native frames."""
from __future__ import annotations
from git_visualizer.localization import tr

import os
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QToolButton, QWidget

from git_visualizer.presentation.theme import colors


class _ChromeButton(QToolButton):
    """Flat system-style hit area with a DPI-independent vector glyph."""

    def __init__(self,host,name,description,callback,parent):
        super().__init__(parent)
        self.host=host
        self.kind=name
        self.setObjectName("window_"+name)
        self.setAccessibleName(description)
        self.setToolTip(description)
        # Standard caption-sized rectangle, not a row of tiny framed icons.
        self.setFixedSize(48,32)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.clicked.connect(callback)

    def enterEvent(self,event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self,event):
        super().leaveEvent(event)
        self.update()

    def paintEvent(self,event):
        c=colors()
        p=QPainter(self)
        try:
            active=self.isEnabled() and (self.underMouse() or self.hasFocus() or self.isDown())
            pressed=self.isDown() and self.isEnabled()
            if active:
                if self.kind=="close" and active:
                    bg="#a62620" if pressed else "#c42b1c"
                else:
                    bg=c["selected"] if pressed else c["hover"]
                p.fillRect(self.rect(),QColor(bg))
            fg="#ffffff" if active and self.kind=="close" else c["text" if self.isEnabled() else "disabled"]
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor(fg),1.25,Qt.PenStyle.SolidLine,Qt.PenCapStyle.FlatCap))
            p.translate(self.width()/2,self.height()/2)
            if self.kind=="minimize":
                p.drawLine(QPointF(-6,4),QPointF(6,4))
            elif self.kind=="maximize":
                if self.host.isMaximized():
                    # Only the visible edges of the back square, no colored
                    # fill or doubled strokes where the two windows overlap.
                    p.drawLine(QPointF(-2,-7),QPointF(7,-7))
                    p.drawLine(QPointF(7,-7),QPointF(7,2))
                    p.drawLine(QPointF(-2,-7),QPointF(-2,-3))
                    p.drawLine(QPointF(3,2),QPointF(7,2))
                    p.drawRect(QRectF(-6,-3,9,9))
                else:
                    p.drawRect(QRectF(-5.5,-5.5,11,11))
            else:
                p.drawLine(QPointF(-5.5,-5.5),QPointF(5.5,5.5))
                p.drawLine(QPointF(5.5,-5.5),QPointF(-5.5,5.5))
        finally:
            p.end()


class WindowChrome(QWidget):
    def __init__(self,host,parent):
        super().__init__(parent)
        self.host=host
        self.setObjectName("window_controls")
        layout=QHBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(0)
        self.buttons=[]
        for name,description,callback in (
                ("minimize",tr('Свернуть окно'),host.showMinimized),
                ("maximize",tr('Развернуть окно'),host.toggle_maximized),
                ("close",tr('Закрыть окно'),host.close)):
            button=_ChromeButton(host,name,description,callback,self)
            layout.addWidget(button)
            self.buttons.append(button)
        self.setFixedSize(layout.sizeHint())
        self.refresh_appearance()

    def refresh_appearance(self):
        action=tr('Восстановить окно') if self.host.isMaximized() else tr('Развернуть окно')
        self.buttons[1].setToolTip(action)
        self.buttons[1].setAccessibleName(action)
        for button in self.buttons:
            button.update()


class _MonitorInfo(ctypes.Structure):
    _fields_=[("cbSize",wintypes.DWORD),("rcMonitor",wintypes.RECT),
              ("rcWork",wintypes.RECT),("dwFlags",wintypes.DWORD)]


class _MinMaxInfo(ctypes.Structure):
    _fields_=[(name,wintypes.POINT) for name in
              ("ptReserved","ptMaxSize","ptMaxPosition","ptMinTrackSize","ptMaxTrackSize")]


def enable_native_frame(host):
    """Keep actual Windows system move/resize and system menu without drawing a caption."""
    if os.name!="nt":
        return
    user32=ctypes.WinDLL("user32",use_last_error=True)
    hwnd=int(host.winId())
    if getattr(host,"_chrome_hwnd",None)==hwnd:
        return
    host._chrome_hwnd=hwnd
    get_style=user32.GetWindowLongW
    set_style=user32.SetWindowLongW
    get_style.argtypes=[wintypes.HWND,ctypes.c_int]
    get_style.restype=wintypes.LONG
    set_style.argtypes=[wintypes.HWND,ctypes.c_int,wintypes.LONG]
    set_style.restype=wintypes.LONG
    style=get_style(hwnd,-16)
    # WS_THICKFRAME + WS_SYSMENU + WS_MINIMIZEBOX + WS_MAXIMIZEBOX.
    set_style(hwnd,-16,style|0x00040000|0x00080000|0x00020000|0x00010000)
    pos=user32.SetWindowPos
    pos.argtypes=[wintypes.HWND,wintypes.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wintypes.UINT]
    pos(hwnd,None,0,0,0,0,0x0001|0x0002|0x0004|0x0010|0x0020)


def native_frame_event(host,message):
    """Windows owns dragging, non-client edge resize and maximize work-area selection."""
    if os.name!="nt" or not getattr(host,"_chrome_hwnd",None):
        return None
    msg=wintypes.MSG.from_address(int(message))
    if msg.message==0x0083:  # WM_NCCALCSIZE: no drawn caption or non-client borders.
        return True,0
    if msg.message not in (0x0084,0x0024):
        return None
    user32=ctypes.WinDLL("user32",use_last_error=True)
    dpr=max(1.,host.devicePixelRatioF())
    if msg.message==0x0024:  # WM_GETMINMAXINFO
        monitor=user32.MonitorFromWindow
        monitor.argtypes=[wintypes.HWND,wintypes.DWORD]
        monitor.restype=wintypes.HANDLE
        info=_MonitorInfo()
        info.cbSize=ctypes.sizeof(info)
        query=user32.GetMonitorInfoW
        query.argtypes=[wintypes.HANDLE,ctypes.POINTER(_MonitorInfo)]
        query.restype=wintypes.BOOL
        if query(monitor(msg.hWnd,2),ctypes.byref(info)):
            limits=_MinMaxInfo.from_address(msg.lParam)
            work,screen=info.rcWork,info.rcMonitor
            limits.ptMaxPosition.x=work.left-screen.left
            limits.ptMaxPosition.y=work.top-screen.top
            limits.ptMaxSize.x=work.right-work.left
            limits.ptMaxSize.y=work.bottom-work.top
            minimum=host.minimumSizeHint().expandedTo(host.minimumSize())
            limits.ptMinTrackSize.x=max(limits.ptMinTrackSize.x,round(minimum.width()*dpr))
            limits.ptMinTrackSize.y=max(limits.ptMinTrackSize.y,round(minimum.height()*dpr))
            return True,0
        return None
    rect=wintypes.RECT()
    query=user32.GetWindowRect
    query.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
    query.restype=wintypes.BOOL
    if not query(msg.hWnd,ctypes.byref(rect)):
        return None
    x=ctypes.c_short(msg.lParam&0xffff).value-rect.left
    y=ctypes.c_short((msg.lParam>>16)&0xffff).value-rect.top
    if not host.isMaximized() and not host.isFullScreen():
        border=round(7*dpr)
        left,right=x<border,x>=rect.right-rect.left-border
        top,bottom=y<border,y>=rect.bottom-rect.top-border
        if top and left: return True,13
        if top and right: return True,14
        if bottom and left: return True,16
        if bottom and right: return True,17
        if left: return True,10
        if right: return True,11
        if top: return True,12
        if bottom: return True,15
    if host.chrome_draggable_at(QPoint(round(x/dpr),round(y/dpr))):
        return True,2  # HTCAPTION (including double click and restore-on-drag)
    return True,1
