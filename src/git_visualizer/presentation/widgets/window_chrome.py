"""Compact Windows main-window controls; dialogs keep their native frames."""
from __future__ import annotations

import os
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QToolButton, QWidget

from git_visualizer.presentation.theme import colors


class WindowChrome(QWidget):
    def __init__(self, host, parent):
        super().__init__(parent)
        self.host = host
        self.setObjectName("window_controls")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(2)
        self.buttons = []
        for name, description, callback in (
                ("minimize","Свернуть окно",host.showMinimized),
                ("maximize","Развернуть окно",host.toggle_maximized),
                ("close","Закрыть окно",host.close)):
            button = QToolButton(self)
            button.setObjectName("window_"+name)
            button.setAccessibleName(description)
            button.setToolTip(description)
            button.setFixedSize(34,28)
            button.clicked.connect(callback)
            layout.addWidget(button)
            self.buttons.append(button)
        self.setFixedSize(layout.sizeHint())
        self.refresh_appearance()

    def refresh_appearance(self):
        c=colors()
        for i,button in enumerate(self.buttons):
            pix=QPixmap(20,20)
            pix.fill(Qt.GlobalColor.transparent)
            p=QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor(c["text"]),1.35))
            if i==0:
                p.drawLine(QPointF(5,13),QPointF(15,13))
            elif i==1:
                if self.host.isMaximized():
                    p.drawRect(QRectF(8,5,7,7))
                    p.fillRect(QRectF(4,8,7,7),QColor(c["canvas"]))
                    p.drawRect(QRectF(4,8,7,7))
                else:
                    p.drawRect(QRectF(5,5,10,10))
            else:
                p.drawLine(QPointF(5,5),QPointF(15,15))
                p.drawLine(QPointF(15,5),QPointF(5,15))
            p.end()
            button.setIcon(QIcon(pix))
            button.setIconSize(QSize(20,20))
            hover=c["delete"] if i==2 else c["hover"]
            button.setStyleSheet("QToolButton {background: transparent; border: 0; padding: 2px;} QToolButton:hover {background:%s; border-radius:4px;} QToolButton:focus {border:1px solid %s;}"%(hover,c["accent"]))
        action="Восстановить окно" if self.host.isMaximized() else "Развернуть окно"
        self.buttons[1].setToolTip(action)
        self.buttons[1].setAccessibleName(action)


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
