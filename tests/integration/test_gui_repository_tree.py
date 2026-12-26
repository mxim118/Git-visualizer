"""FR-REPO-10 via GraphView's real menu and the Qt dialog."""
import threading
import time
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest

from git_visualizer.main import build_repository_controller
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.presentation.windows.main_window import MainWindow
from .test_gui_operation_flow import wait_until
from .test_repository_tree import mktree, oid, commit
from git_visualizer.infrastructure.git.git_runner import GitRunner


def show(qt_app, settings, path, oid):
    window=MainWindow(build_repository_controller(),settings)
    window.show()
    c=window._controller
    c.open_repository(str(path))
    wait_until(qt_app,lambda: c.workspace is not None)
    menu=window.workspace_page.graph_view.build_commit_menu(oid)
    action=next(a for a in menu.actions() if a.objectName()=="graph_repository_tree")
    assert action.isEnabled()
    action.trigger()
    assert window._repository_tree_dialog is not None
    return window, window._repository_tree_dialog


def prepare(make_repo,git):
    path=make_repo(commits=2)
    root=git(path,"rev-parse","HEAD").strip()
    r=GitRunner()
    b=oid(r,path,"hash-object","-w","--stdin",data=b"content")
    l=oid(r,path,"hash-object","-w","--stdin",data=b"../outside")
    wide=mktree(r,path,[("100644","blob",b,f"f{i:03d}".encode()) for i in range(201)])
    t=mktree(r,path,[("040000","tree",wide,b"one"),("040000","tree",wide,b"two"),
                    ("120000","blob",l,b"link"),("160000","commit",root,b"module")])
    head=commit(r,path,t,root)
    git(path,"update-ref","refs/heads/main",head)
    return path,head,wide


def test_pinned_tree_lazy_pages_cache_links_enter(qt_app,app_settings,make_repo,git,monkeypatch):
    path,head,wide=prepare(make_repo,git)
    window,d=show(qt_app,app_settings,path,head)
    c=window._controller
    try:
        wait_until(qt_app,lambda: () in d._levels)
        assert d.property('largeWindow') is True
        assert not hasattr(d, 'dismiss')
        assert d.tree.hasFocus()
        QTest.keyClick(d.tree, Qt.Key.Key_Tab)
        assert d.open_button.hasFocus()
        d.tree.setFocus()
        assert len(d._levels[()])==4 and not d._levels.keys()-{()}
        window._open_repository_tree(git(path,"rev-parse","HEAD^").strip())
        assert window._repository_tree_dialog is d and d.oid==head
        assert d.tree.topLevelItem(0).text(3)==head
        orig=c._snapshot_service.list_tree
        calls=[]
        def record(*a,**kw):
            calls.append(kw["oid"])
            time.sleep(.15)
            return orig(*a,**kw)
        monkeypatch.setattr(c._snapshot_service,"list_tree",record)
        one=d._nodes[(b"one",)]
        d.tree.setCurrentItem(one)
        QTest.keyClick(d.tree, Qt.Key.Key_Return)
        d._nodes[(b"two",)].setExpanded(True)
        wait_until(qt_app,lambda:(b"one",) in d._levels and (b"two",) in d._levels)
        assert d.tree.currentItem() is one
        assert d._counts[(b"one",)]==200 and one.childCount()==201
        d.tree.setCurrentItem(d._more[(b"one",)])
        QTest.keyClick(d.tree,Qt.Key.Key_Return)
        assert d._counts[(b"one",)]==201 and one.childCount()==201
        one.setExpanded(False)
        one.setExpanded(True)
        d._nodes[(b"two",)].setExpanded(True)
        wait_until(qt_app,lambda:(b"two",) in d._levels)
        assert calls==[wide]
        d.tree.setCurrentItem(d._nodes[(b"module",)])
        assert not d.open_button.isEnabled() and "Подмодуль" in d.status.text()
        d.tree.setCurrentItem(d._nodes[(b"link",)])
        QTest.keyClick(d.tree,Qt.Key.Key_Return)
        wait_until(qt_app,lambda:d.link_text.toPlainText()=="../outside")
        assert d.link_text.isReadOnly()
        QTest.keyClick(d,Qt.Key.Key_Escape)
        assert window._repository_tree_dialog is None
    finally:
        window.close()


def test_child_error_retry_responsive_refresh_and_close(qt_app,app_settings,make_repo,git,monkeypatch):
    path,head,wide=prepare(make_repo,git)
    window,d=show(qt_app,app_settings,path,head)
    c=window._controller
    try:
        wait_until(qt_app,lambda:() in d._levels)
        original=c._snapshot_service.list_tree
        def fail(*a,**kw):
            if kw["oid"]==wide:
                raise GitTimeoutError(.01,command=("git","ls-tree"))
            return original(*a,**kw)
        monkeypatch.setattr(c._snapshot_service,"list_tree",fail)
        one=d._nodes[(b"one",)]
        d.tree.setCurrentItem(one)
        one.setExpanded(True)
        wait_until(qt_app,lambda:(b"one",) in d._errors)
        assert "Превышено" in d.status.text() and d.retry_button.isEnabled()
        assert (b"two",) in d._nodes and (b"link",) in d._nodes
        monkeypatch.setattr(c._snapshot_service,"list_tree",original)
        d.retry_button.click()
        wait_until(qt_app,lambda:(b"one",) in d._levels)
        started=threading.Event()
        def slow(*a,**kw):
            started.set()
            time.sleep(.55)
            return original(*a,**kw)
        monkeypatch.setattr(c._snapshot_service,"list_tree",slow)
        d.refresh_button.click()
        wait_until(qt_app,started.is_set)
        fired=[]
        QTimer.singleShot(20,lambda:fired.append(True))
        wait_until(qt_app,lambda:fired and () in d._pending)
        QTest.keyClick(d,Qt.Key.Key_Escape)
        monkeypatch.setattr(c._snapshot_service,"list_tree",original)
        window._open_repository_tree(head)
        d2=window._repository_tree_dialog
        wait_until(qt_app,lambda:() in d2._levels)
        wait_until(qt_app,lambda:"repository_tree" not in c.active_task_names())
        assert len(d2._levels[()])==4
        c.refresh()
        wait_until(qt_app,lambda:() in d2._levels)
        assert d2.oid==head
        c.close_repository()
        assert window._repository_tree_dialog is None
    finally:
        window.close()

def test_empty_root_and_late_error_does_not_replace_refreshed_page(qt_app,app_settings,make_repo,git,monkeypatch):
    path=make_repo()
    r=GitRunner()
    empty=mktree(r,path,[])
    head=commit(r,path,empty)
    git(path,"update-ref","refs/heads/main",head)
    window,d=show(qt_app,app_settings,path,head)
    c=window._controller
    try:
        wait_until(qt_app,lambda:() in d._levels)
        assert d.status.text()=="Нет файлов"
        original=c._snapshot_service.list_tree
        started=threading.Event()
        calls=[]
        def delayed(*a,**kw):
            calls.append(kw["oid"])
            if len(calls)==1:
                started.set()
                time.sleep(.55)
                raise GitTimeoutError(.01,command=("git","ls-tree"))
            return original(*a,**kw)
        monkeypatch.setattr(c._snapshot_service,"list_tree",delayed)
        d.refresh_button.click()
        wait_until(qt_app,started.is_set)
        d.refresh_button.click()
        d.refresh_button.click()
        wait_until(qt_app,lambda:() in d._levels)
        wait_until(qt_app,lambda:"repository_tree" not in c.active_task_names())
        assert len(calls)==2 and d.status.text()=="Нет файлов" and not d._errors
    finally:
        window.close()
