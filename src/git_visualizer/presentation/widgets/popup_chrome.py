"""Round the real Qt popup windows, without replacing their input or geometry."""
from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QPainterPath, QPlatformSurfaceEvent, QRegion
from PySide6.QtWidgets import QComboBox, QDateTimeEdit, QMenu, QWidget

POPUP_RADIUS = 8.0


def prepare_popup_window(widget, *, translucent=False):
    """Suppress the native rectangular Windows drop shadow before the first show."""
    flags = widget.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint
    if flags != widget.windowFlags():
        widget.setWindowFlags(flags)
    if translucent:
        widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        widget.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        widget.setAutoFillBackground(False)


def fit_popup_to_work_area(widget):
    """Keep normal-sized popups above the taskbar; retain Qt's long-menu scrolling."""
    screen = widget.screen()
    if screen is None:
        return
    area = screen.availableGeometry()
    frame = widget.frameGeometry()
    x, y = frame.x(), frame.y()
    if frame.width() <= area.width():
        x = max(area.left(), min(x, area.right()-frame.width()+1))
    if frame.height() <= area.height():
        y = max(area.top(), min(y, area.bottom()-frame.height()+1))
    if (x, y) != (frame.x(), frame.y()):
        widget.move(widget.pos().x()+x-frame.x(), widget.pos().y()+y-frame.y())


def _is_framework_popup(widget):
    if not isinstance(widget, QWidget) or widget.windowType() != Qt.WindowType.Popup:
        return False
    if isinstance(widget, QMenu):
        return not widget.property("gitActionMenu")
    # Qt owns the actual popup containers and their item/date widgets. Keep
    # their layout and native keyboard/mouse handling instead of reimplementing
    # a selector for each combo box or date editor.
    parent = widget.parentWidget()
    return isinstance(parent, (QComboBox, QDateTimeEdit))


def _shape_native_popup(widget):
    if widget.width() <= 1 or widget.height() <= 1:
        return
    path = QPainterPath()
    path.addRoundedRect(QRectF(widget.rect()), POPUP_RADIUS, POPUP_RADIUS)
    widget.setMask(QRegion(path.toFillPolygon().toPolygon()))


class _NativePopupChrome(QObject):
    """Physically clip framework-created menus/selectors; no fake parent fill."""

    def prepare(self, widget):
        if not widget.property("quietRoundedPopup"):
            widget.setProperty("quietRoundedPopup", True)
            prepare_popup_window(widget)
        _shape_native_popup(widget)

    def eventFilter(self, watched, event):  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.Polish and _is_framework_popup(watched):
            self.prepare(watched)
        elif (kind in (QEvent.Type.Resize, QEvent.Type.Show)
              or (kind == QEvent.Type.PlatformSurface
                  and event.surfaceEventType() == QPlatformSurfaceEvent.SurfaceEventType.SurfaceCreated)):
            if isinstance(watched, QWidget) and watched.property("quietRoundedPopup"):
                _shape_native_popup(watched)
                if kind == QEvent.Type.Show:
                    fit_popup_to_work_area(watched)
        return False


def install_popup_chrome(app):
    if getattr(app, "_git_popup_chrome", None) is None:
        chrome = _NativePopupChrome(app)
        app.installEventFilter(chrome)
        app._git_popup_chrome = chrome
        # A caller may apply a theme to an already-created, hidden form.
        for widget in app.allWidgets():
            if _is_framework_popup(widget) and not widget.isVisible():
                chrome.prepare(widget)
