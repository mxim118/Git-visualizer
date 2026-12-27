"""Open historical text through the actual tree and CommitDetailsPanel menus."""
import threading
import time
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.main import build_repository_controller
from git_visualizer.presentation.windows.main_window import MainWindow
from .test_gui_operation_flow import wait_until
from .test_gui_repository_tree import show as show_tree


def snapshot_action(panel, change):
    menu=panel.build_files_menu(change)
    return next(a for a in menu.actions() if a.objectName()=="commit_snapshot_file_action")


def select(qt_app,w,oid):
    w.workspace_page.graph_view.commit_selected.emit(oid)
    p=w.workspace_page.details_panel
    wait_until(qt_app,lambda:p.current_commit is not None and p.current_commit.hash==oid and bool(p.files))
    return p


def test_tree_file_pinned_copy_numbered_nonediting_and_parent_focus(qt_app,app_settings,make_repo,git):
    path=make_repo(commits=2)
    old=git(path,"rev-parse","HEAD^").strip()
    (path/"file0.txt").write_bytes(b"dirty")
    w,tree=show_tree(qt_app,app_settings,path,old)
    try:
        wait_until(qt_app,lambda:(b"file0.txt",) in tree._nodes)
        item=tree._nodes[(b"file0.txt",)]
        tree.tree.setCurrentItem(item)
        assert tree.open_button.isEnabled()
        QTest.keyClick(tree.tree,Qt.Key.Key_Return)
        d=w._snapshot_file_dialog
        assert d is not None and d.parent() is tree
        wait_until(qt_app,lambda:d.result is not None)
        assert d.property('largeWindow') is True
        assert not hasattr(d, 'dismiss')
        assert d.target.commit_oid==old and d.target.path=="file0.txt"
        assert d.heading.toPlainText() == f'{old}\nfile0.txt'
        assert d.result.text=="0\n" and d.model.rowCount()==1
        assert d.model.data(d.model.index(0,0))==1
        assert d.model.data(d.model.index(0,1))=="0"
        assert d.table.hasFocus()
        d.copy_button.click()
        assert QApplication.clipboard().text()=="0\n"
        tree.open_button.click()
        assert w._snapshot_file_dialog is d
        QTest.keyClick(d,Qt.Key.Key_Escape)
        assert w._snapshot_file_dialog is None and w._repository_tree_dialog is tree
        assert tree.tree.currentItem() is item
        assert (path/"file0.txt").read_bytes()==b"dirty"
    finally:
        w.close()


def prepare_changed(make_repo,git):
    path=make_repo(commits=2)
    git(path,"mv","file0.txt","new[ab].txt")
    git(path,"rm","file1.txt")
    (path/"empty.txt").write_bytes(b"")
    (path/"binary.txt").write_bytes(b"x\0y")
    (path/"unicode.txt").write_bytes(b"\xef\xbb\xbfA\r\nB")
    git(path,"add","--","empty.txt","binary.txt","unicode.txt")
    git(path,"-c","user.name=Test","-c","user.email=test@example.com",
        "-c","commit.gpgsign=false","commit","-qm","changes")
    return path,git(path,"rev-parse","HEAD").strip()


def show(qt_app,settings,path,oid):
    w=MainWindow(build_repository_controller(),settings)
    w.show()
    w._controller.open_repository(str(path))
    wait_until(qt_app,lambda:w._controller.workspace is not None)
    return w,select(qt_app,w,oid)


def test_changed_file_menu_rename_deleted_binary_empty_and_copy(qt_app,app_settings,make_repo,git):
    path,head=prepare_changed(make_repo,git)
    w,p=show(qt_app,app_settings,path,head)
    try:
        changes={ch.path:ch for ch in p.files}
        gone=snapshot_action(p,changes["file1.txt"])
        assert changes["file1.txt"].change_type is FileChangeType.DELETED
        assert not gone.isEnabled() and "удал" in gone.toolTip().lower()
        assert not snapshot_action(p,None).isEnabled()
        for name,kind in (("new[ab].txt","text"),("empty.txt","empty"),("binary.txt","non_text"),
                          ("unicode.txt","text")):
            action=snapshot_action(p,changes[name])
            assert action.isEnabled()
            action.trigger()
            d=w._snapshot_file_dialog
            wait_until(qt_app,lambda:d.result is not None)
            assert d.target.path==name and d.result.kind==kind
            if name=="new[ab].txt":
                assert d.result.text=="0\n"
            elif name=="unicode.txt":
                assert d.result.lines==("A","B") and d.result.text=="A\nB"
                d.copy_button.click()
                assert QApplication.clipboard().text()=="A\nB"
                d.table.selectRow(1)
                d.table.setFocus()
                QTest.keyClick(d.table,Qt.Key.Key_C,Qt.KeyboardModifier.ControlModifier)
                assert QApplication.clipboard().text()=="B"
            else:
                assert not d.copy_button.isEnabled() and str(d.result.size) in d.status.text()
            d.close()
            assert w._snapshot_file_dialog is None
    finally:
        w.close()


def test_timeout_retry_refresh_close_late_callback(qt_app,app_settings,make_repo,git,monkeypatch):
    path,head=prepare_changed(make_repo,git)
    w,p=show(qt_app,app_settings,path,head)
    c=w._controller
    try:
        change=next(ch for ch in p.files if ch.path=="unicode.txt")
        original=c._snapshot_service.read_file
        def fail(*a,**kw):
            raise GitTimeoutError(.01,command=("git","cat-file"))
        monkeypatch.setattr(c._snapshot_service,"read_file",fail)
        snapshot_action(p,change).trigger()
        d=w._snapshot_file_dialog
        wait_until(qt_app,lambda:"Превышено" in d.notice.text())
        assert d.retry_button.isEnabled() and not d.copy_button.isEnabled()
        started=threading.Event()
        calls=[]
        def slow(*a,**kw):
            calls.append(True)
            if len(calls)==1:
                started.set()
                time.sleep(.55)
                return fail()
            return original(*a,**kw)
        monkeypatch.setattr(c._snapshot_service,"read_file",slow)
        d.retry_button.click()
        wait_until(qt_app,started.is_set)
        fired=[]
        QTimer.singleShot(20,lambda:fired.append(True))
        wait_until(qt_app,lambda:fired and d.loading)
        c.refresh_snapshot_file(d.view)
        c.refresh_snapshot_file(d.view)
        wait_until(qt_app,lambda:d.result is not None)
        assert len(calls)==2 and d.result.text=="A\nB"
        d.close()
        started.clear()
        calls.clear()
        snapshot_action(p,change).trigger()
        wait_until(qt_app,started.is_set)
        QTest.keyClick(w._snapshot_file_dialog,Qt.Key.Key_Escape)
        monkeypatch.setattr(c._snapshot_service,"read_file",original)
        snapshot_action(p,change).trigger()
        d2=w._snapshot_file_dialog
        wait_until(qt_app,lambda:d2.result is not None)
        wait_until(qt_app,lambda:"snapshot_file" not in c.active_task_names())
        assert d2.result.text=="A\nB"
        c.close_repository()
        assert w._snapshot_file_dialog is None
    finally:
        w.close()


def test_large_tree_snapshot_and_reflog_fit_and_have_one_exit(qt_app, app_settings, make_repo, git):
    from pathlib import Path
    import os
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QFrame, QPushButton, QScrollArea

    font = qt_app.font()
    fonts = []
    for name in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf"):
        path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
        if path.is_file():
            index = QFontDatabase.addApplicationFont(str(path))
            if index >= 0:
                fonts.append(index)
    if fonts:
        qt_app.setFont(QFont("Segoe UI", 9))

    def verify(dialog):
        qt_app.processEvents()
        assert dialog.screen().availableGeometry().contains(dialog.frameGeometry())
        card = dialog.findChild(QFrame, "large_window_card")
        assert card is None
        assert dialog.windowTitle()
        assert dialog.windowFlags() & Qt.WindowType.WindowCloseButtonHint
        assert not any(b.text().strip() in ("Закрыть", "Close", "✕", "×")
                       for b in dialog.findChildren(QPushButton))
        scroll = dialog.findChild(QScrollArea, "large_window_scroll")
        for button in dialog.findChildren(QPushButton):
            if button.isVisible():
                if scroll is not None and scroll.widget().isAncestorOf(button):
                    scroll.ensureWidgetVisible(button)
                    qt_app.processEvents()
                assert button.width() >= button.minimumSizeHint().width(), button.text()
                assert dialog.rect().contains(button.mapTo(dialog, button.rect().bottomRight())), button.text()

    w=None
    try:
        path=make_repo(commits=2)
        oid=git(path,"rev-parse","HEAD").strip()
        w,tree=show_tree(qt_app,app_settings,path,oid)
        wait_until(qt_app,lambda:(b"file0.txt",) in tree._nodes)
        verify(tree)
        tree.tree.setCurrentItem(tree._nodes[(b"file0.txt",)])
        tree.open_button.click()
        viewer=w._snapshot_file_dialog
        wait_until(qt_app,lambda:viewer.result is not None)
        verify(viewer)
        QTest.keyClick(viewer,Qt.Key.Key_Escape)
        assert w._snapshot_file_dialog is None
        assert tree.close()
        menu=w.workspace_page.graph_view.build_background_menu()
        menu.actions()[0].trigger()
        reflog=w._reflog_dialog
        wait_until(qt_app,lambda:reflog.table.topLevelItemCount()>=2)
        verify(reflog)
        QTest.keyClick(reflog,Qt.Key.Key_Escape)
        assert w._reflog_dialog is None
    finally:
        if w is not None:
            w.close()
        qt_app.setFont(font)
        for index in reversed(fonts):
            QFontDatabase.removeApplicationFont(index)
