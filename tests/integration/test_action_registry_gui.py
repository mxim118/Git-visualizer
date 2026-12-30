"""Actual production shell menus, keyboard and existing action routes."""
from threading import Event

from PySide6.QtCore import QEvent, QPoint, QTimer, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLineEdit

from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog
from .test_gui_main_flow import wait_until
from .test_repository_tabs import browse_repository_chooser, ui_open, window

CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier


def press_ru(widget, letter, *, repeat=False):
    key=ord(letter.upper())
    override=QKeyEvent(QEvent.Type.ShortcutOverride,key,CTRL,letter)
    QApplication.sendEvent(widget,override)
    event=QKeyEvent(QEvent.Type.KeyPress,key,CTRL,letter,repeat,1)
    QApplication.sendEvent(widget,event)


def focus(widget, qt_app):
    widget.window().activateWindow()
    qt_app.processEvents()
    widget.setFocus(Qt.FocusReason.OtherFocusReason)
    qt_app.processEvents()


def test_start_menu_and_real_open_switch_refresh_search_routes(window, qt_app, monkeypatch, make_repo):
    win, errors=window
    actions=win.actions
    assert {k for k,a in actions.items() if a.isEnabled()} == {"open","settings","journal"}
    assert actions["open"].shortcut().toString()=="Ctrl+O"
    assert actions["next"].shortcut().toString()=="Ctrl+Tab"
    assert actions["refresh"].shortcut().toString()=="F5"
    start=win.active_pane.start_screen.open_button
    focus(start,qt_app)
    for key,mod in ((Qt.Key.Key_F,CTRL),(Qt.Key.Key_W,CTRL),(Qt.Key.Key_F5,Qt.KeyboardModifier.NoModifier)):
        QTest.keyClick(start,key,mod)
    assert win.tab_count==0

    # Activate the menu's global Settings action by keyboard.
    seen=[]
    def dismiss_settings():
        modal=QApplication.activeModalWidget()
        seen.append(isinstance(modal,SettingsDialog))
        if modal:
            QTest.keyClick(modal,Qt.Key.Key_Escape)
    menu=win.action_registry.menu
    menu.popup(win.mapToGlobal(QPoint(15,35)))
    qt_app.processEvents()
    menu.setActiveAction(actions["settings"])
    QTimer.singleShot(0,dismiss_settings)
    QTest.keyClick(menu,Qt.Key.Key_Return)
    assert seen==[True]
    first,second=make_repo("first"),make_repo("second")
    paths=iter((first,second))
    chooser_calls=[]
    def choose(*args):
        chooser_calls.append(True)
        assert not actions["open"].isEnabled()
        return str(next(paths))
    monkeypatch.setattr(QFileDialog,"getExistingDirectory",choose)
    focus(start,qt_app)
    QTest.keyClick(start,Qt.Key.Key_O,CTRL)
    wait_until(qt_app,lambda: win.tab_count==1 and win.active_pane.workspace_page.workspace_data is not None
               and not win.active_pane.controller.active_task_names(),timeout=45)
    a=win.active_pane
    graph_a=a.workspace_page.graph_view
    focus(graph_a,qt_app)
    assert not actions["next"].isEnabled() and not actions["previous"].isEnabled()
    QTest.keyClick(graph_a,Qt.Key.Key_Tab,CTRL)
    assert win.active_pane is a
    QTimer.singleShot(0,browse_repository_chooser)
    press_ru(graph_a,"щ")
    wait_until(qt_app,lambda: win.tab_count==2 and win.active_pane.workspace_page.workspace_data is not None
               and not win.active_pane.controller.active_task_names(),timeout=45)
    b=win.active_pane
    assert len(chooser_calls)==2 and b is not a
    # The same common Settings action is available from a populated tab by mouse.
    menu.popup(win.mapToGlobal(QPoint(15,35)))
    qt_app.processEvents()
    QTimer.singleShot(0,dismiss_settings)
    QTest.mouseClick(menu,Qt.MouseButton.LeftButton,pos=menu.actionGeometry(actions['settings']).center())
    assert seen == [True,True]
    graph_b=b.workspace_page.graph_view
    focus(graph_b,qt_app)
    QTest.keyClick(graph_b,Qt.Key.Key_Tab,CTRL)
    assert win.active_pane is a
    focus(graph_a,qt_app)
    QTest.keyClick(graph_a,Qt.Key.Key_Tab,CTRL|SHIFT)
    assert win.active_pane is b
    focus(graph_b,qt_app)
    press_ru(graph_b,"а")
    assert not b.search_overlay.isHidden()
    QTest.keyClick(b.search_overlay.query_edit,Qt.Key.Key_Escape)
    assert b.search_overlay.isHidden()
    fit=[]
    graph_b.fit_graph_action.triggered.connect(lambda:fit.append(True))
    focus(graph_b,qt_app)
    wait_until(qt_app,lambda: graph_b.fit_graph_action.isEnabled(),timeout=20)
    assert QApplication.activeWindow() is win
    # Esc restores the source Search button. Clicking the graph returns its
    # own WidgetWithChildrenShortcut context just as a user would.
    QTest.mouseClick(graph_b.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(5,5))
    qt_app.processEvents()
    assert graph_b.hasFocus()
    QTest.keyClick(graph_b,Qt.Key.Key_0,CTRL)
    assert fit==[True]
    loaded=[]
    b.controller.repository_loaded.connect(loaded.append)
    focus(graph_b,qt_app)
    QTest.keyClick(graph_b,Qt.Key.Key_F5)
    wait_until(qt_app,lambda: len(loaded)==1 and not b.controller.active_task_names(),timeout=45)
    b.workspace_page.set_busy(True)
    qt_app.processEvents()
    assert not actions["refresh"].isEnabled()
    QTest.keyClick(graph_b,Qt.Key.Key_F5)
    assert len(loaded)==1 and not b.controller.active_task_names()
    b.workspace_page.set_busy(False)
    assert not errors


def test_input_modal_repeat_and_close_draft_protection(window,qt_app,monkeypatch,make_repo):
    win,errors=window
    root=make_repo("draft")
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    graph=pane.workspace_page.graph_view
    chooser=[]
    monkeypatch.setattr(QFileDialog,"getExistingDirectory",lambda *a:chooser.append(True) or "")
    focus(graph,qt_app)
    QTest.keyClick(graph,Qt.Key.Key_F,CTRL)
    line=pane.search_overlay.query_edit
    assert not pane.search_overlay.isHidden()
    line.setText("keep input")
    for key,mod in ((Qt.Key.Key_O,CTRL),(Qt.Key.Key_W,CTRL),(Qt.Key.Key_F,CTRL),
                    (Qt.Key.Key_F5,Qt.KeyboardModifier.NoModifier),(Qt.Key.Key_Tab,CTRL)):
        focus(line,qt_app)
        QTest.keyClick(line,key,mod)
    assert not chooser and win.tab_count==1 and line.text()=="keep input"
    line.selectAll()
    focus(line,qt_app)
    QTest.keyClick(line,Qt.Key.Key_C,CTRL)
    assert QApplication.clipboard().text()=="keep input"
    QTest.keyClick(line,Qt.Key.Key_Escape)
    assert pane.search_overlay.isHidden()

    dialog=QDialog(win)
    dialog.setModal(True)
    editor=QLineEdit(dialog)
    dialog.show()
    wait_until(qt_app,lambda: QApplication.activeModalWidget() is dialog,timeout=10)
    focus(editor,qt_app)
    QTest.keyClick(editor,Qt.Key.Key_O,CTRL)
    # Even an event deliberately sent to the owner cannot bypass modality.
    press_ru(graph,"щ")
    assert not chooser and win.tab_count==1
    QTest.keyClick(dialog,Qt.Key.Key_Escape)
    wait_until(qt_app,lambda: QApplication.activeModalWidget() is None,timeout=10)
    focus(graph,qt_app)
    QTimer.singleShot(0,browse_repository_chooser)
    QTest.keyClick(graph,Qt.Key.Key_O,CTRL)
    for _ in range(5):
        press_ru(graph,"щ",repeat=True)
    assert chooser==[True]

    pane.commit_overlay.message_edit.setPlainText("uncommitted draft")
    confirm=[]
    monkeypatch.setattr(win,"_confirm",lambda *a:confirm.append(a) or False)
    press_ru(graph,"ц")
    wait_until(qt_app,lambda: bool(confirm) and not win._pending_closes,timeout=30)
    for _ in range(5):
        press_ru(graph,"ц",repeat=True)
    assert win.tab_count==1 and len(confirm)==1
    monkeypatch.setattr(win,"_confirm",lambda *a:True)
    press_ru(graph,"ц")
    wait_until(qt_app,lambda: win.tab_count==0,timeout=30)
    assert not win.actions["close"].isEnabled() and win.actions["settings"].isEnabled()
    assert not errors


def test_close_hotkey_disabled_during_actual_write(window,qt_app,monkeypatch,make_repo,git):
    win,errors=window
    root=make_repo("writing")
    (root/"file0.txt").write_text("dirty")
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    entered,release=Event(),Event()
    original=GitRepository.stage_all
    def slow(self):
        entered.set()
        assert release.wait(50)
        return original(self)
    monkeypatch.setattr(GitRepository,"stage_all",slow)
    try:
        pane.workspace_page.changes_panel.stage_all_button.click()
        wait_until(qt_app,lambda: entered.is_set() and not win.actions["close"].isEnabled(),timeout=30)
        graph=pane.workspace_page.graph_view
        focus(graph,qt_app)
        QTest.keyClick(graph,Qt.Key.Key_W,CTRL)
        assert win.tab_count==1 and not win._pending_closes
        release.set()
        wait_until(qt_app,lambda: not pane.controller.active_task_names() and win.actions["close"].isEnabled(),timeout=40)
        assert "file0.txt" in git(root,"diff","--cached","--name-only") and not errors
    finally:
        release.set()


def test_f5_routes_through_enabled_local_refresh(window,qt_app,monkeypatch,make_repo):
    win,errors=window
    root=make_repo("F5")
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    coordinator=win.refresh_coordinator
    applied,legacy=[],[]
    pane.controller.local_refresh_applied.connect(applied.append)
    pane.controller.repository_loaded.connect(legacy.append)
    coordinator.set_enabled(True)
    coordinator.set_active_visible(True)
    try:
        wait_until(qt_app,lambda: bool(applied),timeout=45)
        coordinator.watcher.blockSignals(True)
        coordinator.poll.stop()
        (root/"file0.txt").write_text("outside edit")
        prior=len(applied)
        pane.commit_overlay.message_edit.setPlainText("draft despite refresh")
        focus(pane.workspace_page.graph_view,qt_app)
        QTest.keyClick(pane.workspace_page.graph_view,Qt.Key.Key_F5)
        wait_until(qt_app,lambda: len(applied)>prior,timeout=45)
        assert not legacy and applied[-1].snapshot.changes and not applied[-1].graph_changed
        assert pane.commit_overlay.message=="draft despite refresh" and not errors
    finally:
        coordinator.set_enabled(False)
