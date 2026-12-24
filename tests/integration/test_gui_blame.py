"""Blame toggling and existing graph reveal, via real Qt windows."""
from dataclasses import replace
import threading
import time
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest

from git_visualizer.infrastructure.git.git_errors import GitOutputParseError, GitTimeoutError
from git_visualizer.main import build_repository_controller
from git_visualizer.presentation.windows.main_window import MainWindow
from .test_gui_operation_flow import wait_until


def prepare(make_repo,git,depth=1):
    path=make_repo(commits=0)
    (path/"sample[ab].txt").write_bytes(b"first\n\tsecond\r\nthird")
    git(path,"add","--","sample[ab].txt")
    def add(msg,empty=False):
        git(path,"-c","user.name=Автор","-c","user.email=test@example.com",
            "-c","commit.gpgsign=false","commit","-q",
            *(["--allow-empty"] if empty else []),"-m",msg)
    add("root")
    root=git(path,"rev-parse","HEAD").strip()
    for i in range(depth-1):
        add(f"empty {i}",True)
    return path,root,git(path,"rev-parse","HEAD").strip()


def show(qt_app,settings,path,head,limit=100,monkeypatch=None,counts=None):
    c=build_repository_controller()
    w=MainWindow(c,settings)
    c.set_history_limit(limit)
    w.show()
    c.open_repository(str(path))
    wait_until(qt_app,lambda:c.workspace is not None and not w.workspace_page.graph_view.is_building)
    if counts is not None:
        original=c._snapshot_service.read_file
        def read(*a,**kw):
            counts.append(kw["target"])
            return original(*a,**kw)
        monkeypatch.setattr(c._snapshot_service,"read_file",read)
    action=next(a for a in w.workspace_page.graph_view.build_commit_menu(head).actions()
                if a.objectName()=="graph_repository_tree")
    action.trigger()
    tree=w._repository_tree_dialog
    wait_until(qt_app,lambda:(b"sample[ab].txt",) in tree._nodes)
    tree.tree.setCurrentItem(tree._nodes[(b"sample[ab].txt",)])
    tree.open_button.click()
    dialog=w._snapshot_file_dialog
    wait_until(qt_app,lambda:dialog.result is not None)
    return w,tree,dialog


def test_toggle_preserves_row_no_reread_and_reveals_unloaded_commit(qt_app,app_settings,make_repo,git,monkeypatch):
    path,root,head=prepare(make_repo,git,depth=6)
    reads=[]
    w,tree,d=show(qt_app,app_settings,path,head,limit=2,monkeypatch=monkeypatch,counts=reads)
    c=w._controller
    try:
        assert root not in {x.hash for x in c.workspace.commits}
        assert d.model.lines==("first","\tsecond","third")
        original=c._snapshot_service.blame_file
        calls=[]
        def record(*a,**kw):
            calls.append(True)
            return original(*a,**kw)
        monkeypatch.setattr(c._snapshot_service,"blame_file",record)
        d.table.setCurrentIndex(d.model.index(1,1))
        d.blame_button.click()
        wait_until(qt_app,lambda:bool(d.model.blame))
        assert d.model.columnCount()==5 and d.table.currentIndex().row()==1
        assert root in d.model.data(d.model.index(1,0))
        assert d.model.data(d.model.index(1,1))=="Автор"
        assert d.model.data(d.model.index(1,3))==2
        assert d.model.data(d.model.index(1,4))=="\tsecond"
        assert "граница" in d.status.text()
        d.blame_button.click()
        assert d.model.columnCount()==2 and d.table.currentIndex().row()==1
        d.blame_button.click()
        wait_until(qt_app,lambda:bool(d.model.blame))
        assert d.table.currentIndex().row()==1 and len(calls)==1 and len(reads)==1

        pages=[];details=[];centered=[]
        load=c.load_more_history
        files=c.load_commit_files
        center=w.workspace_page.graph_view.center_on_commit
        def local_page(**kw):
            pages.append(kw)
            return load(**kw)
        def local_files(h,**kw):
            details.append((h,kw))
            return files(h,**kw)
        def center_spy(h,**kw):
            centered.append((h,kw))
            return center(h,**kw)
        monkeypatch.setattr(c,"load_more_history",local_page)
        monkeypatch.setattr(c,"load_commit_files",local_files)
        monkeypatch.setattr(w.workspace_page.graph_view,"center_on_commit",center_spy)
        assert d.reveal_button.isEnabled()
        history=c._history_service.get_history
        def fail_page(*a,**kw):
            if kw.get("local_only"):
                raise GitTimeoutError(.01,command=("git","log"))
            return history(*a,**kw)
        monkeypatch.setattr(c._history_service,"get_history",fail_page)
        d.reveal_button.click()
        wait_until(qt_app,lambda:"Превышено время ожидания Git" in d.status.text())
        assert w._snapshot_file_dialog is d and d.model.blame and d.reveal_button.isEnabled()
        monkeypatch.setattr(c._history_service,"get_history",history)
        wait_until(qt_app,lambda:"load-older-history" not in c.active_task_names())
        d.reveal_button.click()
        wait_until(qt_app,lambda:w._snapshot_file_dialog is None)
        assert w.workspace_page.selected_commit_hash==root
        assert pages and all(k.get("local_only") for k in pages)
        assert (root,{"local_only":True}) in details
        assert (root,{"ensure_visible":True}) in centered
        assert not tree.isVisible()
        w._open_repository_tree(head)
        assert w._repository_tree_dialog is tree and tree.isVisible()
        assert tree.tree.currentItem() is tree._nodes[(b"sample[ab].txt",)]
    finally:
        w.close()


def test_timeout_cancel_late_response_and_unavailable_reveal_keeps_text(qt_app,app_settings,make_repo,git,monkeypatch):
    path,root,head=prepare(make_repo,git)
    w,tree,d=show(qt_app,app_settings,path,head)
    c=w._controller
    try:
        original=c._snapshot_service.blame_file
        def fail(*a,**kw):
            raise GitOutputParseError("incomplete")
        monkeypatch.setattr(c._snapshot_service,"blame_file",fail)
        d.table.setCurrentIndex(d.model.index(1,1))
        d.blame_button.click()
        wait_until(qt_app,lambda:"Blame недоступен" in d.status.text())
        assert not d.model.blame and d.model.lines[1]=="\tsecond"
        assert d.table.currentIndex().row()==1
        started=threading.Event()
        def slow(*a,**kw):
            started.set();time.sleep(.55)
            return original(*a,**kw)
        monkeypatch.setattr(c._snapshot_service,"blame_file",slow)
        d.blame_button.click()
        wait_until(qt_app,started.is_set)
        fired=[]
        QTimer.singleShot(20,lambda:fired.append(True))
        wait_until(qt_app,lambda:fired and d.blame_loading)
        d.blame_button.click()
        wait_until(qt_app,lambda:"blame" not in c.active_task_names())
        assert not d.model.blame and not d.blame_loading and d.table.currentIndex().row()==1
        def unavailable(*a,**kw):
            rows=original(*a,**kw)
            return tuple(replace(line,oid="1"*40) for line in rows)
        monkeypatch.setattr(c._snapshot_service,"blame_file",unavailable)
        d.blame_button.click()
        wait_until(qt_app,lambda:bool(d.model.blame))
        d.reveal_button.click()
        wait_until(qt_app,lambda:not d.is_reveal_current("1"*40))
        assert w._snapshot_file_dialog is d and d.isVisible() and d.model.blame
        assert "недоступ" in d.status.text().lower() or "не найден" in d.status.text().lower()
        assert d.reveal_button.isEnabled()
        c.refresh_snapshot_file(d.view)
        wait_until(qt_app,lambda:d.result is not None)
        started.clear()
        monkeypatch.setattr(c._snapshot_service,"blame_file",slow)
        d.blame_button.click()
        wait_until(qt_app,started.is_set)
        QTest.keyClick(d,Qt.Key.Key_Escape)
        monkeypatch.setattr(c._snapshot_service,"blame_file",original)
        tree.open_button.click()
        d2=w._snapshot_file_dialog
        wait_until(qt_app,lambda:d2.result is not None)
        wait_until(qt_app,lambda:"blame" not in c.active_task_names())
        assert not d2.model.blame
        assert d2.model.lines==("first","\tsecond","third")
        c.close_repository()
        assert w._snapshot_file_dialog is None
    finally:
        w.close()

def test_blame_and_text_preserve_frame_at_right_edge(qt_app,app_settings,make_repo,git):
    path,_,head=prepare(make_repo,git)
    w,_,d=show(qt_app,app_settings,path,head)
    try:
        # Start inside the available work area near its right edge, not at x=0.
        area=d.screen().availableGeometry()
        assert area.contains(d.frameGeometry())
        d.resize(max(d.minimumSizeHint().width(),min(680,area.width()-110)),min(400,area.height()-30))
        qt_app.processEvents()
        margin=5
        d.move(area.right()-d.frameGeometry().width()-margin+1,area.top()+margin)
        qt_app.processEvents()
        original=d.frameGeometry()
        assert area.contains(original), (area,original)
        d.table.selectRow(1)
        for _ in range(2):
            d.blame_button.click()
            wait_until(qt_app,lambda:bool(d.model.blame))
            assert d.frameGeometry()==original and d.table.currentIndex().row()==1
            buttons=(d.blame_button,d.reveal_button,d.copy_button,d.retry_button,d.dismiss)
            for button in buttons:
                assert d.actions.rect().contains(button.geometry())
                assert button.width()>=button.minimumSizeHint().width()
            bar=d.table.horizontalScrollBar()
            assert bar.maximum()>0
            bar.setValue(bar.maximum())
            assert d.table.columnAt(d.table.viewport().width()-1)==4
            d.blame_button.click()
            qt_app.processEvents()
            assert not d.model.blame and d.frameGeometry()==original
            assert d.table.currentIndex().row()==1 and bar.value()==0
    finally:
        w.close()


def test_blame_disabled_for_too_many_lines_and_binary(qt_app,app_settings,make_repo,git):
    path=make_repo(commits=0)
    (path/"sample[ab].txt").write_bytes(b"x\n"*10001)
    (path/"binary").write_bytes(b"x\0y")
    git(path,"add","--","sample[ab].txt","binary")
    git(path,"-c","user.name=Test","-c","user.email=test@example.com",
        "-c","commit.gpgsign=false","commit","-qm","limits")
    head=git(path,"rev-parse","HEAD").strip()
    w,tree,d=show(qt_app,app_settings,path,head)
    try:
        assert len(d.result.lines)==10001 and not d.blame_button.isEnabled()
        assert "10000" in d.blame_button.toolTip()
        d.close()
        tree.tree.setCurrentItem(tree._nodes[(b"binary",)])
        tree.open_button.click()
        d2=w._snapshot_file_dialog
        wait_until(qt_app,lambda:d2.result is not None)
        assert d2.result.kind=="non_text" and not d2.blame_button.isEnabled()
    finally:
        w.close()
