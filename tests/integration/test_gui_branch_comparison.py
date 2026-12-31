"""Real Qt branch menu and directed comparison, including latest-request semantics."""
import threading
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from git_visualizer.main import build_repository_controller
from git_visualizer.presentation.windows.main_window import MainWindow
from git_visualizer.presentation.dialogs.branch_comparison_dialog import BranchComparisonDialog
from git_visualizer.infrastructure.git.git_errors import BranchPairUnavailable, GitTimeoutError
from git_visualizer.infrastructure.git.git_runner import GitRunner
from .test_gui_operation_flow import wait_until
from .test_commit_files_and_diff import commit_all
from .test_repository_tree import commit
from .test_side_by_side import contents
from .test_branch_comparison import RA,RB,RC,frozen


def prepare(make_repo,git):
    path=make_repo(commits=1)
    (path/"sample.txt").write_text("first\nold\nlast\n",encoding="utf8")
    a=commit_all(git,path,"base")
    (path/"sample.txt").write_text("first\nnew\nmore\nlast\n",encoding="utf8")
    b=commit_all(git,path,"target")
    write=GitRunner()
    c=commit(write,path,contents(write,path,{b"sample.txt":b"replacement\n",b"file0.txt":b"0\n"}),a)
    git(path,"update-ref",RA,a)
    git(path,"update-ref",RB,b)
    git(path,"update-ref",RC,a)
    git(path,"update-ref","refs/heads/origin/topic",a)
    git(path,"symbolic-ref","refs/remotes/origin/HEAD",RB)
    (path/"file0.txt").write_text("dirty\n",encoding="utf8")
    return path,a,b,c


def open_window(qt_app,settings,path):
    ctrl=build_repository_controller()
    window=MainWindow(ctrl,settings)
    ctrl.set_history_limit(1)
    window.resize(980,650);window.show()
    ctrl.open_repository(str(path))
    wait_until(qt_app,lambda:ctrl.workspace is not None and not window.workspace_page.graph_view.is_building
               and not window.workspace_page.branches_panel._busy)
    return window,ctrl


def menu_compare(w,base,target,*,swap=False):
    panel=w.workspace_page.branches_panel
    remote=base.startswith("refs/remotes/")
    name=base.removeprefix("refs/remotes/" if remote else "refs/heads/")
    assert panel.select_branch(name,remote=remote)
    menu=panel._create_remote_branch_context_menu() if remote else panel._create_local_branch_context_menu()
    assert panel.compare_branches_action.isEnabled() and panel.compare_branches_action in menu.actions()
    failures=[]
    def select():
        dialog=QApplication.activeModalWidget()
        try:
            assert isinstance(dialog,BranchComparisonDialog)
            assert dialog.base_label.text()==base
            names=[dialog.target_combo.itemData(i) for i in range(dialog.target_combo.count())]
            assert base not in names and "refs/remotes/origin/HEAD" not in names
            assert target in names
            if base==RA:
                assert "refs/heads/origin/topic" in names and RB in names and RC in names
            dialog.target_combo.setCurrentIndex(dialog.target_combo.findData(target))
            if swap:
                dialog.swap_button.click()
                assert dialog.refs==(target,base)
            dialog.compare_button.click()
        except BaseException as exc:
            failures.append(exc)
            if dialog is not None:
                dialog.reject()
    QTimer.singleShot(10,select)
    panel.compare_branches_action.trigger()
    menu.deleteLater()
    assert not failures,failures


def select_file(w,qt_app,path):
    overlay=w.comparison_overlay
    index=next(i for i,f in enumerate(overlay.files) if f.change.path==path)
    overlay.files_tree.setCurrentItem(overlay.files_tree.topLevelItem(index))
    overlay.files_tree.setFocus()
    QTest.keyClick(overlay.files_tree,Qt.Key.Key_Return)
    d=w.diff_overlay.diff_view
    wait_until(qt_app,lambda:not w.diff_overlay.isHidden() and d.side_button.isEnabled() and d.is_editor_visible)
    return d


def test_branch_pair_outside_graph_fixed_diff_repeat_and_graph_a(qt_app,app_settings,make_repo,git,monkeypatch):
    path,a,b,c=prepare(make_repo,git);w,ctrl=open_window(qt_app,app_settings,path)
    try:
        # Only the graph tip is loaded, not A's old commit. A separate
        # branch comparison must not depend on graph membership or move A.
        assert a not in {x.hash for x in ctrl.workspace.commits}
        graph=w.workspace_page.graph_view
        graph.compare_base_requested.emit(b)
        assert w._compare_base_hash==b and graph.compare_base_hash==b
        calls=[];resolve=ctrl._branch_service.resolve_branch_pair
        def track(*args,**kw):
            calls.append(kw["refs"]);return resolve(*args,**kw)
        monkeypatch.setattr(ctrl._branch_service,"resolve_branch_pair",track)
        before=frozen(git,path)
        menu_compare(w,RA,RB)
        overlay=w.comparison_overlay
        wait_until(qt_app,lambda:overlay.comparison is not None and not overlay.is_loading)
        assert RA in overlay.base_label.text() and a in overlay.base_label.text()
        assert RB in overlay.target_label.text() and b in overlay.target_label.text()
        assert overlay.summary_label.text() and overlay.files
        assert w._compare_base_hash==b and graph.compare_base_hash==b
        assert frozen(git,path)==before

        # Move B externally while the old result is open. The old selected
        # file must still compare the fixed A and B, not the new ref value.
        git(path,"update-ref",RB,c)
        changed=frozen(git,path)
        d=select_file(w,qt_app,"sample.txt")
        assert "+new" in d.text and "+replacement" not in d.text
        d.side_button.click()
        assert a in d.side_view.labels[0].text() and b in d.side_view.labels[1].text()
        assert d.side_view.models[0].rowCount()==d.side_view.models[1].rowCount()
        QTest.keyClick(w.diff_overlay,Qt.Key.Key_Escape)
        wait_until(qt_app,lambda:w.diff_overlay.isHidden() and w.focusWidget() is overlay.files_tree)
        assert overlay.selected_file.change.path=="sample.txt"
        assert not overlay.isHidden() and calls==[(RA,RB)]
        overlay.repeat_button.click()
        wait_until(qt_app,lambda:overlay.comparison is not None and c in overlay.target_label.text())
        assert calls==[(RA,RB),(RA,RB)]
        d=select_file(w,qt_app,"sample.txt")
        assert "+replacement" in d.text
        w.diff_overlay.close_button.click()
        wait_until(qt_app,lambda:w.focusWidget() is overlay.files_tree)
        QTest.keyClick(overlay.files_tree,Qt.Key.Key_Escape)
        wait_until(qt_app,lambda:overlay.isHidden() and w.focusWidget() is w.workspace_page.branches_panel.tree)
        assert overlay.comparison is None
        assert w._compare_base_hash==b and graph.compare_base_hash==b
        assert frozen(git,path)==changed

        # A remote action and Swap choose exact full names, same OID is
        # a valid empty result; then the previous global A survives.
        menu_compare(w,RC,RA,swap=True)
        wait_until(qt_app,lambda:overlay.comparison is not None and not overlay.is_loading)
        assert RA in overlay.base_label.text() and RC in overlay.target_label.text()
        assert overlay.summary_label.text()=="Различий нет" and not overlay.open_diff_button.isEnabled()
        assert w._compare_base_hash==b and graph.compare_base_hash==b
        overlay.close_button.click()
    finally:
        w.close()


def test_deleted_ref_error_then_repeat(qt_app,app_settings,make_repo,git,monkeypatch):
    path,a,b,c=prepare(make_repo,git);w,ctrl=open_window(qt_app,app_settings,path)
    try:
        git(path,"update-ref","-d",RB)
        menu_compare(w,RA,RB)
        overlay=w.comparison_overlay
        wait_until(qt_app,lambda:not overlay.is_loading and "Обновите список веток" in overlay.status_label.text())
        assert overlay.comparison is None and overlay.files_tree.topLevelItemCount()==0
        assert not overlay.open_diff_button.isEnabled() and overlay.repeat_button.isEnabled()
        git(path,"update-ref",RB,b)
        overlay.repeat_button.click()
        wait_until(qt_app,lambda:overlay.comparison is not None and not overlay.is_loading)
        assert b in overlay.target_label.text()
        resolve=ctrl._branch_service.resolve_branch_pair
        def timeout(*args,**kw):
            raise GitTimeoutError(.01,command=("git","for-each-ref"))
        monkeypatch.setattr(ctrl._branch_service,"resolve_branch_pair",timeout)
        overlay.repeat_button.click()
        wait_until(qt_app,lambda:not overlay.is_loading and "Превышено время ожидания Git" in overlay.status_label.text())
        assert overlay.comparison is None and overlay.repeat_button.isEnabled()
        monkeypatch.setattr(ctrl._branch_service,"resolve_branch_pair",resolve)
        overlay.repeat_button.click()
        wait_until(qt_app,lambda:overlay.comparison is not None)
    finally:
        w.close()


def test_restored_ref_then_close_returns_to_start(qt_app,app_settings,make_repo,git,monkeypatch):
    path,_,b,_=prepare(make_repo,git)
    w,ctrl=open_window(qt_app,app_settings,path)
    def click_visible(button):
        where=button.mapTo(w,button.rect().center())
        assert w.childAt(where) is button and button.isEnabled()
        QTest.mouseClick(button,Qt.MouseButton.LeftButton)
    def close_repository_from_toolbar():
        top_bar=w.workspace_page.top_bar
        options=top_bar.options_button
        assert options.isVisible() and options.isEnabled()
        menu=options.menu()
        menu.popup(options.mapToGlobal(options.rect().bottomLeft()))
        qt_app.processEvents()
        close_action=next(a for a in menu.actions() if a.text()==top_bar.close_button.text())
        assert close_action.isEnabled()
        QTest.mouseClick(menu,Qt.MouseButton.LeftButton,pos=menu.actionGeometry(close_action).center())
    started,release=threading.Event(),threading.Event()
    try:
        menu_compare(w,RA,RB)
        overlay=w.comparison_overlay
        wait_until(qt_app,lambda:overlay.comparison is not None)
        git(path,"update-ref","-d",RB)
        overlay.repeat_button.click()
        wait_until(qt_app,lambda:not overlay.is_loading and overlay.comparison is None)
        assert overlay.status_label.text() and overlay.repeat_button.isEnabled()
        git(path,"update-ref",RB,b)
        overlay.repeat_button.click()
        wait_until(qt_app,lambda:overlay.comparison is not None and b in overlay.target_label.text())

        # Close a completed comparison, and then one with a late read in flight.
        assert overlay.close_button.text()=="Закрыть сравнение"
        click_visible(overlay.close_button)
        assert overlay.isHidden() and w.stack.currentWidget() is w.workspace_page
        close_repository_from_toolbar()
        assert ctrl.repository is None and w.stack.currentWidget() is w.start_screen

        ctrl.open_repository(str(path))
        wait_until(qt_app,lambda:ctrl.workspace is not None and not w.workspace_page.branches_panel._busy)
        real=ctrl._branch_service.resolve_branch_pair
        def delayed(*args,**kwargs):
            started.set()
            assert release.wait(8)
            return real(*args,**kwargs)
        monkeypatch.setattr(ctrl._branch_service,"resolve_branch_pair",delayed)
        menu_compare(w,RA,RB)
        wait_until(qt_app,started.is_set)
        click_visible(overlay.close_button)
        close_repository_from_toolbar()
        release.set()
        wait_until(qt_app,lambda:not ctrl.active_task_names())
        assert overlay.isHidden() and w.stack.currentWidget() is w.start_screen and ctrl.repository is None
    finally:
        release.set()
        w.close()


def test_close_replace_refresh_invalidates_pending(qt_app,app_settings,make_repo,git,monkeypatch):
    path,a,b,c=prepare(make_repo,git);w,ctrl=open_window(qt_app,app_settings,path)
    gate=threading.Event();started=threading.Event()
    resolve=ctrl._branch_service.resolve_branch_pair
    calls=[]
    def slow(*args,**kw):
        calls.append(kw["refs"])
        if len(calls)==1:
            started.set();assert gate.wait(60)
            raise BranchPairUnavailable("stale query")
        return resolve(*args,**kw)
    monkeypatch.setattr(ctrl._branch_service,"resolve_branch_pair",slow)
    try:
        menu_compare(w,RA,RB)
        overlay=w.comparison_overlay
        wait_until(qt_app,started.is_set)
        assert overlay.is_loading and not ctrl.compare_branches((RA,RB))
        fired=[];QTimer.singleShot(20,lambda:fired.append(True))
        wait_until(qt_app,lambda:fired)
        overlay.close_button.click()
        menu_compare(w,RA,RC)
        overlay.close_button.click()
        menu_compare(w,RB,RA)
        gate.set()
        wait_until(qt_app,lambda:overlay.comparison is not None and not overlay.is_loading)
        assert calls==[(RA,RB),(RB,RA)]
        assert RB in overlay.base_label.text() and RA in overlay.target_label.text()

        # Refresh closes the branch view and invalidates a delayed reply.
        gate.clear();started.clear()
        def delayed(*args,**kw):
            started.set();assert gate.wait(60)
            return resolve(*args,**kw)
        monkeypatch.setattr(ctrl._branch_service,"resolve_branch_pair",delayed)
        overlay.repeat_button.click()
        wait_until(qt_app,started.is_set)
        assert ctrl.refresh()
        gate.set()
        wait_until(qt_app,lambda:overlay.isHidden() and "branch-comparison" not in ctrl.active_task_names()
                   and "load-workspace" not in ctrl.active_task_names())
        assert overlay.isHidden() and w._branch_comparison_refs is None
    finally:
        gate.set()
        w.close()

def test_dialog_tab_swap_escape_and_disabled(qt_app):
    dialog=BranchComparisonDialog(RA,(RA,RB,RC))
    dialog.show()
    qt_app.processEvents()
    try:
        dialog.target_combo.setCurrentIndex(dialog.target_combo.findData(RB))
        dialog.target_combo.setFocus()
        QTest.keyClick(dialog.target_combo,Qt.Key.Key_Tab)
        assert dialog.swap_button.hasFocus()
        QTest.keyClick(dialog.swap_button,Qt.Key.Key_Space)
        assert dialog.refs==(RB,RA)
        QTest.keyClick(dialog,Qt.Key.Key_Escape)
        assert not dialog.isVisible()
    finally:
        dialog.close()
    unavailable=BranchComparisonDialog(RA,(RA,))
    try:
        assert not unavailable.compare_button.isEnabled() and not unavailable.swap_button.isEnabled()
    finally:
        unavailable.close()


def test_lossy_paths_and_ref_display_collision_disable_only_invalid_choice(qt_app):
    from git_visualizer.domain.models import Branch, FileChange, ComparedFile, CommitComparison, DiffSummary
    from git_visualizer.domain.enums import FileChangeType
    from git_visualizer.domain.models.branch import BranchTip
    from git_visualizer.presentation.widgets.branches_panel import BranchesPanel
    from git_visualizer.presentation.widgets.comparison_overlay import ComparisonOverlay
    oid1,oid2="a"*40,"b"*40
    name="bad\ufffd"
    invalid=Branch(name=name,is_remote=False,is_current=False,commit_hash=oid1,
                   raw_ref_name=b"refs/heads/bad\xff")
    valid=Branch(name=name,is_remote=False,is_current=False,commit_hash=oid2,
                 raw_ref_name=("refs/heads/"+name).encode())
    other=Branch(name="topic",is_remote=False,is_current=True,commit_hash=oid1)
    panel=BranchesPanel()
    overlay=ComparisonOverlay()
    try:
        panel.set_branches((invalid,valid,other))
        group=panel.tree.topLevelItem(0)
        panel.tree.setCurrentItem(group.child(0))
        assert not panel.compare_branches_action.isEnabled()
        panel.tree.setCurrentItem(group.child(1))
        assert panel.compare_branches_action.isEnabled()
        bad=ComparedFile(change=FileChange(path=r"bad\xff",raw_path=b"bad\xff",
                         change_type=FileChangeType.ADDED),additions=1,deletions=0)
        good=ComparedFile(change=FileChange(path=name,raw_path=name.encode(),
                          change_type=FileChangeType.ADDED),additions=1,deletions=0)
        result=CommitComparison(files=(bad,good),summary=DiffSummary(changed_files=2,additions=2,deletions=0,binary_files=0))
        overlay.show_comparison(BranchTip(ref_name=RA,hash=oid1),BranchTip(ref_name=RB,hash=oid2),result)
        overlay.files_tree.setCurrentItem(overlay.files_tree.topLevelItem(0))
        assert not overlay.open_diff_button.isEnabled() and "путь нельзя подменять" in overlay.open_diff_button.toolTip()
        overlay.files_tree.setCurrentItem(overlay.files_tree.topLevelItem(1))
        assert overlay.open_diff_button.isEnabled()
    finally:
        overlay.close()
        panel.close()
