"""User-facing historical DiffOverlay, real controller and disposable repositories."""
import threading
from PySide6.QtCore import QTimer

from git_visualizer.main import build_repository_controller
from git_visualizer.presentation.windows.main_window import MainWindow
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError
from .test_gui_operation_flow import wait_until
from .test_commit_files_and_diff import commit_all
from .test_repository_tree import state


def prepare(make_repo, git):
    path=make_repo(commits=1)
    (path/"wide.txt").write_text("".join(f"old {n:03} " + "x"*150 + "\n" for n in range(220)),encoding="utf8")
    (path/"other.txt").write_text("old\n",encoding="utf8")
    base=commit_all(git,path,"base")
    (path/"wide.txt").write_text("".join(f"new {n:03} " + "y"*150 + "\n" for n in range(230)),encoding="utf8")
    (path/"other.txt").write_text("new\n",encoding="utf8")
    target=commit_all(git,path,"target")
    (path/"file0.txt").write_bytes(b"dirty worktree data")
    return path,base,target


def open_window(qt_app,settings,path):
    ctrl=build_repository_controller()
    w=MainWindow(ctrl,settings)
    w.resize(980,650);w.show()
    ctrl.open_repository(str(path))
    wait_until(qt_app,lambda:ctrl.workspace is not None and not w.workspace_page.graph_view.is_building)
    return w,ctrl


def select(w,qt_app,commit,path):
    w.workspace_page.graph_view.commit_selected.emit(commit)
    panel=w.workspace_page.details_panel
    wait_until(qt_app,lambda:any(f.path==path for f in panel.files))
    item=panel.files_tree.topLevelItem(next(i for i,f in enumerate(panel.files) if f.path==path))
    panel.files_tree.setCurrentItem(item)


def test_commit_and_ab_scroll_toggle_without_new_git(qt_app,app_settings,make_repo,git,monkeypatch):
    path,base,target=prepare(make_repo,git)
    before=state(git,path)
    w,c=open_window(qt_app,app_settings,path)
    try:
        calls=[];svc=c._diff_service
        first=svc.get_file_diff;compare=svc.get_comparison_diff
        def read(*a,**kw):
            calls.append("commit")
            return first(*a,**kw)
        def ab(*a,**kw):
            calls.append("ab")
            return compare(*a,**kw)
        monkeypatch.setattr(svc,"get_file_diff",read)
        monkeypatch.setattr(svc,"get_comparison_diff",ab)
        select(w,qt_app,target,"wide.txt")
        d=w.diff_overlay.diff_view
        wait_until(qt_app,lambda:d.side_button.isEnabled() and d.is_editor_visible)
        original=d.text
        assert d.unified_button.isChecked() and "+new 000" in original
        d.side_button.click();qt_app.processEvents()
        assert d.stack.currentWidget() is d.side_view and d.side_button.isChecked()
        view=d.side_view
        assert base in view.labels[0].text() and target in view.labels[1].text()
        assert "wide.txt" in view.labels[0].text() and "wide.txt" in view.labels[1].text()
        assert view.models[0].rowCount()==view.models[1].rowCount()==231
        assert view.models[0].data(view.models[0].index(1,0))==1
        assert view.models[1].data(view.models[1].index(1,0))==1
        assert view.models[0].data(view.models[0].index(230,0)) is None
        assert view.models[1].data(view.models[1].index(230,0))==230
        left,right=view.left,view.right
        left.verticalScrollBar().setValue(50)
        assert left.verticalScrollBar().value()==right.verticalScrollBar().value()==50
        right.verticalScrollBar().setValue(101)
        assert left.verticalScrollBar().value()==right.verticalScrollBar().value()==101
        left.horizontalScrollBar().setValue(100)
        assert left.horizontalScrollBar().value()>0 and right.horizontalScrollBar().value()==0
        right.horizontalScrollBar().setValue(210)
        assert right.horizontalScrollBar().value()!=left.horizontalScrollBar().value()
        assert not left.wordWrap() and not right.wordWrap()
        d.unified_button.click()
        assert d.is_editor_visible and d.text==original
        d.side_button.click()
        assert view.left.verticalScrollBar().value()==101
        assert calls==["commit"]
        w.diff_overlay.close_button.click()
        graph=w.workspace_page.graph_view
        graph.compare_base_requested.emit(base)
        graph.compare_with_base_requested.emit(target)
        comp=w.comparison_overlay
        wait_until(qt_app,lambda:comp.comparison is not None)
        item=next(comp.files_tree.topLevelItem(i) for i in range(comp.files_tree.topLevelItemCount())
                  if comp.files_tree.topLevelItem(i).text(0)=="wide.txt")
        comp.files_tree.setCurrentItem(item)
        comp.open_diff_button.click()
        wait_until(qt_app,lambda:d.side_button.isEnabled() and d.is_editor_visible)
        d.side_button.click()
        assert base in d.side_view.labels[0].text() and target in d.side_view.labels[1].text()
        assert calls==["commit","ab"]
        assert state(git,path)==before
    finally:
        w.close()


def test_close_replace_late_same_target_no_stale_result(qt_app,app_settings,make_repo,git,monkeypatch):
    path,base,target=prepare(make_repo,git)
    w,c=open_window(qt_app,app_settings,path)
    started=threading.Event();gate=threading.Event()
    calls=[];first=c._diff_service.get_file_diff
    def slow(*args,**kwargs):
        calls.append(args[2].path)
        if len(calls)==1:
            started.set();gate.wait(8)
            raise GitOutputParseError("late obsolete failure")
        return first(*args,**kwargs)
    monkeypatch.setattr(c._diff_service,"get_file_diff",slow)
    errors=[]
    monkeypatch.setattr(w,"_show_error",lambda *a,**kw:errors.append(a))
    try:
        select(w,qt_app,target,"wide.txt")
        wait_until(qt_app,started.is_set)
        d=w.diff_overlay.diff_view
        assert "Загрузка" in d.message_text and not d.side_button.isEnabled()
        fired=[];QTimer.singleShot(20,lambda:fired.append(True))
        wait_until(qt_app,lambda:fired)
        w.diff_overlay.close_button.click()
        panel=w.workspace_page.details_panel
        items={panel.files_tree.topLevelItem(i).text(0):panel.files_tree.topLevelItem(i)
               for i in range(panel.files_tree.topLevelItemCount())}
        panel.files_tree.setCurrentItem(items["other.txt"])
        panel.files_tree.setCurrentItem(items["wide.txt"])
        gate.set()
        wait_until(qt_app,lambda:d.side_button.isEnabled() and d.is_editor_visible)
        assert calls==["wide.txt","wide.txt"] and not errors
        d.side_button.click()
        assert d.side_view.models[0].rowCount()==231
    finally:
        gate.set()
        w.close()


def test_no_hunks_keeps_unified_worktree_stays_legacy(qt_app,app_settings,make_repo,git):
    path=make_repo(commits=1)
    (path/"copy.txt").write_bytes((path/"file0.txt").read_bytes())
    target=commit_all(git,path,"copy")
    (path/"file0.txt").write_bytes(b"worktree\n")
    w,c=open_window(qt_app,app_settings,path)
    try:
        select(w,qt_app,target,"copy.txt")
        d=w.diff_overlay.diff_view
        wait_until(qt_app,lambda:d.mode_bar.isVisible())
        assert not d.side_button.isEnabled() and "Нет текстовых фрагментов" in d.side_reason.text()
        assert d.is_editor_visible and "copy from" in d.text
        w.diff_overlay.close_button.click()
        panel=w.workspace_page.changes_panel
        wait_until(qt_app,lambda:bool(panel.unstaged_files))
        # Existing Changes double-click/explicit diff action uses the same overlay.
        item=next(panel.unstaged_tree.topLevelItem(i) for i in range(panel.unstaged_tree.topLevelItemCount())
                  if "file0.txt" in panel.unstaged_tree.topLevelItem(i).text(0))
        panel.unstaged_tree.setCurrentItem(item)
        panel.diff_button.click()
        wait_until(qt_app,lambda:d.is_editor_visible and "+worktree" in d.text)
        assert d.mode_bar.isHidden() and w._diff_overlay_kind=="worktree"
    finally:
        w.close()
