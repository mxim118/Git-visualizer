"""One Actions menu and layout-independent, focus-safe dispatch for the shell."""
from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtGui import QAction, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QComboBox, QLineEdit, QPlainTextEdit,
    QTextEdit, QWidget, QMenu,
)


_ACTIONS = (
    ("open", "Открыть репозиторий…", "Ctrl+O"),
    ("close", "Закрыть текущую вкладку", "Ctrl+W"),
    ("next", "Следующая вкладка", "Ctrl+Tab"),
    ("previous", "Предыдущая вкладка", "Ctrl+Shift+Tab"),
    ("refresh", "Обновить локальное состояние", "F5"),
    ("search", "Поиск коммитов", "Ctrl+F"),
    ("favorite", "Добавить в избранное", ""),
    ("worktrees", "Рабочие деревья", ""),
    ("submodules", "Подмодули", ""),
    ("git_config", "Git Config", ""),
    ("root_ignore", "Редактор .gitignore", ""),
    ("lfs", "Git LFS", ""),
    ("remote_settings", "Настройки remote…", ""),
    ("identity_settings", "Git Identity…", ""),
    ("settings", "Настройки…", ""),
    ("journal", "Журнал Git-команд", ""),
)

# Qt may expose a Latin key, a Cyrillic Unicode code, or (on Windows)
# the native virtual key for the same physical Ctrl chord.
_LETTERS = {
    ord("O"): "open", ord("Щ"): "open",
    ord("W"): "close", ord("Ц"): "close",
    ord("F"): "search", ord("А"): "search",
}


def action_for_key(event: QKeyEvent) -> str | None:
    modifiers, key = event.modifiers(), event.key()
    ctrl, shift = Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier
    if modifiers == Qt.KeyboardModifier.NoModifier and key == Qt.Key.Key_F5:
        return "refresh"
    if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
        if modifiers in (ctrl, ctrl | shift):
            return "previous" if key == Qt.Key.Key_Backtab or modifiers & shift else "next"
        return None
    if modifiers != ctrl:
        return None
    # Some layouts/platforms deliver lower-case Unicode or a control code
    # instead of the Qt letter code. Do not match any other modifier chord.
    if 0 < key <= 0x10ffff:
        upper = chr(key).upper()
        if len(upper) == 1 and ord(upper) in _LETTERS:
            return _LETTERS[ord(upper)]
    value = event.text().upper()
    if len(value) == 1 and ord(value) in _LETTERS:
        return _LETTERS[ord(value)]
    return {0x4F: "open", 0x57: "close", 0x46: "search"}.get(event.nativeVirtualKey())


def is_editor(widget: QWidget, host: QWidget) -> bool:
    """Preserve native editing, local search and item-editor focus handling."""
    while widget is not host and widget is not None:
        if isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return True
        if isinstance(widget, QComboBox) and widget.isEditable():
            return True
        widget = widget.parentWidget()
    return False


def _tip(button, shortcut):
    text = button.toolTip()
    if shortcut not in text:
        button.setToolTip(f"{text} ({shortcut})" if text else shortcut)


class ActionRegistry(QObject):
    """The actual QAction is the only command dispatcher.

    The menu retains the canonical shortcut text. Its QAction shortcuts are
    WidgetShortcut (on the menu itself); outside the menu one guarded event
    filter dispatches the same QAction, not a second QShortcut. This avoids
    double invocation and Qt layout ambiguities without stealing text input.
    """
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.actions = {}
        self._dispatching = False
        self._closed = False
        self.menu = QMenu("Действия",host)
        host.menuBar().hide()
        self.menu.setObjectName("actions_menu")
        for key, title, shortcut in _ACTIONS:
            if key == "settings":
                self.menu.addSeparator()
            action = QAction(title, self.menu)
            action.setObjectName(f"action_{key}")
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
                action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
                action.setAutoRepeat(False)
                action.setShortcutVisibleInContextMenu(True)
            action.triggered.connect(lambda _checked=False, name=key: self.execute(name))
            self.menu.addAction(action)
            self.actions[key] = action
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self.sync)
        self.menu.aboutToShow.connect(self.sync)
        host.runner.tasks_changed.connect(self.schedule_sync)
        QApplication.instance().installEventFilter(self)
        self.sync()

    def close(self):
        """Unsubscribe a closed shell even while Python/Qt still retains it."""
        if self._closed:
            return
        self._closed = True
        self._sync_timer.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self.host.runner.tasks_changed.disconnect(self.schedule_sync)
        self.menu.aboutToShow.disconnect(self.sync)

    def schedule_sync(self):
        if not self._closed and not self._sync_timer.isActive():
            self._sync_timer.start(0)

    def configure_pane(self, pane):
        if self._closed:
            return
        _tip(pane.start_screen.open_button, "Ctrl+O")
        pane.start_screen.more_menu.addSeparator()
        pane.start_screen.more_menu.addAction(self.actions["journal"])
        pane.start_screen.more_menu.aboutToShow.connect(self.sync)
        # The canonical actions live in the existing compact repository toolbar
        # button, not in an additional unthemed native menu-bar row.
        pane.workspace_page.top_bar.options_button.setMenu(self.menu)
        self._pane_tips(pane)

    @staticmethod
    def _pane_tips(pane):
        _tip(pane.workspace_page.top_bar.close_button, "Ctrl+W")
        _tip(pane.workspace_page.top_bar.refresh_button, "F5")
        _tip(pane.workspace_page.details_panel.search_button, "Ctrl+F")

    def sync(self):
        if self._closed:
            return
        pane = self.host.active_pane
        ready = pane is not None and not self.host._closing_requested
        opened = ready and pane in self.host.panes
        self.actions["open"].setEnabled(bool(ready and self.host.can_choose_repository()))
        self.actions["settings"].setEnabled(bool(ready))
        self.actions["journal"].setEnabled(bool(ready))
        self.actions["remote_settings"].setEnabled(bool(opened and pane.workspace_page.top_bar.remote_settings_button.isEnabled()))
        self.actions["identity_settings"].setEnabled(bool(opened and pane.workspace_page.top_bar.identity_settings_button.isEnabled()))
        self.actions["git_config"].setEnabled(bool(opened and pane.controller.location is not None))
        self.actions["root_ignore"].setEnabled(bool(opened and pane.controller.location is not None))
        self.actions["lfs"].setEnabled(bool(opened and pane.controller.location is not None))
        self.actions["worktrees"].setEnabled(bool(opened and pane.controller.location is not None))
        self.actions["submodules"].setEnabled(bool(opened and pane.controller.location is not None))
        self.actions['favorite'].setText(self.host.favorite_action_text(pane))
        self.actions['favorite'].setEnabled(bool(opened and self.host.can_toggle_favorite(pane)))
        self.actions["close"].setEnabled(bool(
            opened and self.host.can_close_pane(pane)
            and pane.workspace_page.top_bar.close_button.isEnabled()))
        for name in ("next", "previous"):
            self.actions[name].setEnabled(bool(opened and self.host.tab_count > 1))
        self.actions["refresh"].setEnabled(bool(
            opened and pane.workspace_page.top_bar.refresh_button.isEnabled()))
        self.actions["search"].setEnabled(bool(
            opened and pane.workspace_page.details_panel.search_button.isEnabled()))
        if pane is not None:
            self._pane_tips(pane)

    def execute(self, name):
        if self._closed:
            return
        self.sync()
        if (self._dispatching or QApplication.activeModalWidget() is not None
                or not self.actions[name].isEnabled()):
            return
        pane = self.host.active_pane
        self._dispatching = True
        try:
            if name == "open":
                self.host.choose_repository()
            elif name == "close":
                pane.workspace_page.top_bar.close_button.click()
            elif name in ("next", "previous"):
                self.host.cycle_tab(1 if name == "next" else -1)
            elif name == "refresh":
                pane.workspace_page.top_bar.refresh_button.click()
            elif name == "search":
                pane.workspace_page.details_panel.search_button.click()
            elif name == "remote_settings":
                pane.workspace_page.top_bar.remote_settings_button.click()
            elif name == "identity_settings":
                pane.workspace_page.top_bar.identity_settings_button.click()
            elif name == "settings":
                pane._open_settings_dialog()
            elif name == "git_config":
                pane._open_git_config()
            elif name == "lfs":
                pane._open_lfs()
            elif name == "root_ignore":
                pane._open_root_ignore()
            elif name == "journal":
                self.host.open_git_journal()
            elif name == "worktrees":
                pane._open_worktrees()
            elif name == "submodules":
                pane._open_submodules()
            elif name == 'favorite':
                self.host.toggle_favorite(pane)
        finally:
            self._dispatching = False
            self.sync()

    def eventFilter(self, watched, event):
        if self._closed:
            return False
        kind = event.type()
        if (kind == QEvent.Type.EnabledChange and isinstance(watched, QWidget)
                and self.host.isAncestorOf(watched)):
            self.schedule_sync()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            # A disabled QAction/button cannot emit triggered/clicked. Explain an
            # actual attempt on Close without ever enabling or executing a write guard.
            pane = self.host.active_pane
            if (pane is not None and self.host.tab_count and self.host.isVisible()
                    and QApplication.activeModalWidget() is None):
                bar = pane.workspace_page.top_bar
                button = bar.close_button
                on_button = (watched is button or
                             watched is bar and bar.childAt(event.position().toPoint()) is button)
                menu_refusal = (watched is self.menu and self.menu.isVisible()
                                and self.menu.actionAt(event.position().toPoint()) is self.actions["close"]
                                and not self.actions["close"].isEnabled())
                if menu_refusal or (on_button and button.isVisible() and not button.isEnabled()):
                    if menu_refusal:
                        self.menu.close()
                    self.host.explain_close_refusal(pane)
                    event.accept()
                    return True
        if kind not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return False
        if not isinstance(watched, QWidget) or watched.window() is not self.host or not watched.isVisible():
            return False
        if (not self.host.isVisible() or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return False
        focus = QApplication.focusWidget()
        # Prefer the actual event receiver; a focused descendant editor can
        # also cause an ignored key to propagate to its non-editor parent.
        if (is_editor(watched, self.host)
                or focus is not None and focus.window() is self.host and is_editor(focus, self.host)):
            return False
        name = action_for_key(event)
        if name is None:
            return False
        self.sync()
        event.accept()
        if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
            action = self.actions[name]
            if action.isEnabled():
                action.trigger()
            elif name == "close" and self.host.tab_count:
                self.host.explain_close_refusal(self.host.active_pane)
        # Even disabled recognized commands must not accidentally fall
        # through to a tab widget's own Ctrl+Tab handling.
        return True
