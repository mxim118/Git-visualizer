"""Real Qt advanced search, fixed paging, reset and the shared graph reveal."""
import threading
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtTest import QTest

from git_visualizer.main import build_repository_controller
from git_visualizer.presentation.windows.main_window import MainWindow
from git_visualizer.presentation.widgets.search_overlay import SearchOverlay
from git_visualizer.domain.models.search import SearchFilters
from git_visualizer.domain.models import Branch
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError, SearchPcreUnavailable
from .test_gui_operation_flow import wait_until
from .test_advanced_search import DAY,PAGED,fast_import_history


def open_window(qt_app,settings,path,limit=100):
    ctrl=build_repository_controller()
    window=MainWindow(ctrl,settings)
    ctrl.set_history_limit(limit)
    window.resize(1280,800);window.show()
    ctrl.open_repository(str(path))
    wait_until(qt_app,lambda:ctrl.workspace is not None and not window.workspace_page.graph_view.is_building)
    return window,ctrl


def filters(window):
    window.workspace_page.details_panel.search_button.click()
    overlay=window.search_overlay
    if not overlay.filters_button.isChecked():
        overlay.filters_button.click()
    assert overlay.isVisible() and overlay.filters_panel.isVisible()
    return overlay


def enter_paged(overlay):
    overlay.query_edit.setText("pagehit")
    overlay.author_edit.setText("FILTER@EXAMPLE.INVALID")
    overlay.from_check.setChecked(True);overlay.to_check.setChecked(True)
    day=QDate(DAY.year,DAY.month,DAY.day)
    overlay.from_date.setDate(day);overlay.to_date.setDate(day)
    index=overlay.branch_combo.findData(PAGED)
    assert index>0
    overlay.branch_combo.setCurrentIndex(index)


def test_fixed_branch_gui_pages_reveal_outside_graph_and_refresh(qt_app,app_settings,make_repo,git,monkeypatch):
    path=make_repo();created=fast_import_history(path,git)
    git(path,"update-ref","refs/heads/archive",created[-1])
    git(path,"symbolic-ref","refs/remotes/origin/HEAD","refs/remotes/origin/topic")
    w,c=open_window(qt_app,app_settings,path)
    try:
        calls=[];resolve=GitRepository.resolve_branch_ref
        def track(self,**kw):
            calls.append(kw["ref"]);return resolve(self,**kw)
        monkeypatch.setattr(GitRepository,"resolve_branch_ref",track)
        pages=[];details=[]
        more=c.load_more_history;files=c.load_commit_files
        def load(**kw):
            pages.append(kw);return more(**kw)
        def detail(h,**kw):
            details.append((h,kw));return files(h,**kw)
        monkeypatch.setattr(c,"load_more_history",load)
        monkeypatch.setattr(c,"load_commit_files",detail)

        overlay=filters(w);enter_paged(overlay)
        assert overlay.branch_combo.findData("refs/remotes/origin/HEAD")==-1
        assert overlay.date_warning.isVisible() and "хронологии" in overlay.date_warning.text()
        overlay.author_edit.setFocus()
        QTest.keyClick(overlay.author_edit,Qt.Key.Key_Return)
        wait_until(qt_app,lambda:overlay.result_count==100 and not overlay.is_loading)
        assert overlay.has_more and overlay.results_tree.headerItem().text(3)=="Дата коммитера"
        assert PAGED in overlay.active_query_label.text()
        assert created[-1] in overlay.active_query_label.toolTip()
        assert calls==[PAGED]
        target=created[100]
        assert target not in {x.hash for x in c.workspace.commits}
        git(path,"update-ref",PAGED,created[99])
        overlay.load_more_button.click()
        wait_until(qt_app,lambda:overlay.result_count==200 and not overlay.is_loading)
        assert calls==[PAGED] and overlay.has_more
        overlay.load_more_button.click()
        wait_until(qt_app,lambda:overlay.result_count==201 and not overlay.is_loading)
        assert not overlay.has_more and calls==[PAGED]
        item=overlay.results_tree.topLevelItem(100)
        overlay.results_tree.setCurrentItem(item)
        assert overlay.selected_commit_hash==target
        overlay.results_tree.setFocus()
        QTest.keyClick(overlay.results_tree,Qt.Key.Key_Return)
        wait_until(qt_app,lambda:w.selected_commit_hash==target and overlay.isHidden())
        assert pages and all(k.get("local_only") for k in pages)
        assert (target,{"local_only":True}) in details
        assert w._pending_reveal is None and overlay.result_count==0

        # A brand-new query resolves the moved ref; Refresh keeps input but
        # drops the completed query and its page cursor.
        overlay=filters(w)
        assert overlay.author_edit.text()=="FILTER@EXAMPLE.INVALID" and overlay.branch_combo.currentData()==PAGED
        overlay.search_button.click()
        wait_until(qt_app,lambda:overlay.result_count==100 and not overlay.is_loading)
        assert calls==[PAGED,PAGED] and not overlay.has_more
        assert created[99] in overlay.active_query_label.toolTip()
        assert c.refresh()
        wait_until(qt_app,lambda:overlay.result_count==0 and not overlay.is_loading
                   and "load-workspace" not in c.active_task_names())
        assert overlay.query=="pagehit" and overlay.branch_combo.currentData()==PAGED
        assert "История обновлена" in overlay.status_label.text()
        overlay.reset_button.click()
        assert overlay.query=="" and overlay.author_edit.text()=="" and overlay.branch_combo.currentData() is None
        assert not overlay.from_check.isChecked() and not overlay.to_check.isChecked()
        assert not overlay.has_more and w._search_query is None
    finally:
        w.close()


def test_reset_latest_and_refresh_discards_delayed_query(qt_app,app_settings,make_repo,git,monkeypatch):
    path=make_repo(commits=3)
    w,c=open_window(qt_app,app_settings,path,limit=2)
    gate=threading.Event();started=threading.Event()
    real=c._history_service.prepare_advanced_search;calls=[]
    def slow(repo,raw,**kw):
        calls.append(raw.author)
        if len(calls)==1:
            started.set();gate.wait(8)
            raise GitTimeoutError(.01,command=("git","log"))
        return real(repo,raw,**kw)
    monkeypatch.setattr(c._history_service,"prepare_advanced_search",slow)
    try:
        overlay=filters(w)
        overlay.author_edit.setText("first")
        overlay.search_button.click()
        wait_until(qt_app,started.is_set)
        assert overlay.is_loading and not c.search_commits(SearchFilters(author="first"))
        fired=[];QTimer.singleShot(20,lambda:fired.append(True))
        wait_until(qt_app,lambda:fired)
        overlay.reset_button.click()
        assert overlay.author_edit.text()=="" and overlay.result_count==0 and not overlay.is_loading
        overlay.author_edit.setText("middle")
        overlay.search_button.click()
        overlay.author_edit.setText("Test")
        overlay.search_button.click()
        gate.set()
        wait_until(qt_app,lambda:overlay.result_count==3 and not overlay.is_loading)
        assert calls==["first","Test"] and "Превышено" not in overlay.status_label.text()

        # Refresh invalidates an in-flight query; completion must not populate
        # the newly refreshed view. Then retry with current controls.
        gate.clear();started.clear()
        def delayed(repo,raw,**kw):
            started.set();gate.wait(8);return real(repo,raw,**kw)
        monkeypatch.setattr(c._history_service,"prepare_advanced_search",delayed)
        overlay.search_button.click()
        wait_until(qt_app,started.is_set)
        assert c.refresh()
        gate.set()
        wait_until(qt_app,lambda:not overlay.is_loading and overlay.result_count==0
                   and "advanced-search" not in c.active_task_names() and "load-workspace" not in c.active_task_names())
        assert overlay.author_edit.text()=="Test" and w._search_query is None
        monkeypatch.setattr(c._history_service,"prepare_advanced_search",real)
        overlay.search_button.click()
        wait_until(qt_app,lambda:overlay.result_count==3)
    finally:
        gate.set();w.close()


def test_reset_cancels_pending_graph_reveal_and_stale_error(qt_app,app_settings,make_repo,git,monkeypatch):
    path=make_repo(commits=5)
    w,c=open_window(qt_app,app_settings,path,limit=1)
    gate=threading.Event();started=threading.Event()
    real=c._history_service.get_history
    def delayed(*args,**kw):
        if kw.get("local_only"):
            started.set();gate.wait(8)
            raise GitTimeoutError(.01,command=("git","log"))
        return real(*args,**kw)
    monkeypatch.setattr(c._history_service,"get_history",delayed)
    errors=[]
    monkeypatch.setattr(w,"_show_error",lambda *a,**kw:errors.append(a))
    try:
        overlay=filters(w);overlay.author_edit.setText("Test")
        overlay.search_button.click()
        wait_until(qt_app,lambda:overlay.result_count==5)
        overlay.results_tree.setCurrentItem(overlay.results_tree.topLevelItem(4))
        overlay.show_on_graph_button.click()
        wait_until(qt_app,started.is_set)
        assert w._pending_reveal is not None and w._pending_reveal.search_local_only
        overlay.reset_button.click()
        assert w._pending_reveal is None and w._search_query is None and overlay.result_count==0
        gate.set()
        wait_until(qt_app,lambda:"load-older-history" not in c.active_task_names())
        qt_app.processEvents()
        assert not errors and w.selected_commit_hash is None and not overlay.is_revealing
        assert "Введите текст" in overlay.status_label.text()
    finally:
        gate.set();w.close()


def test_reverse_dates_rejected_on_submit_without_git_search(qt_app,app_settings,make_repo,git,monkeypatch):
    w,c=open_window(qt_app,app_settings,make_repo(commits=1))
    commands=[]
    monkeypatch.setattr(c._history_service,"search_commits",lambda *a,**kw:commands.append(kw))
    try:
        overlay=filters(w)
        overlay.from_check.setChecked(True)
        overlay.to_check.setChecked(True)
        overlay.from_date.setDate(QDate(2026,1,11))
        overlay.to_date.setDate(QDate(2026,1,5))
        assert overlay.search_button.isEnabled()
        QTest.mouseClick(overlay.search_button,Qt.MouseButton.LeftButton)
        wait_until(qt_app,lambda:"Недопустимый диапазон дат" in overlay.status_label.text())
        assert not commands and not overlay.is_loading and overlay.result_count==0
        assert overlay.search_button.isEnabled()
    finally:
        w.close()


def test_filter_controls_keyboard_reopen_and_pcre_limit(qt_app,app_settings,make_repo,git,monkeypatch):
    path=make_repo(commits=1)
    w,c=open_window(qt_app,app_settings,path,limit=1)
    real=c._history_service.search_commits
    def unavailable(*a,**kw):
        raise SearchPcreUnavailable("no PCRE")
    monkeypatch.setattr(c._history_service,"search_commits",unavailable)
    try:
        overlay=filters(w)
        overlay.author_edit.setText("БОРИС")
        overlay.from_check.setChecked(True)
        overlay.from_date.setDate(QDate(DAY.year,DAY.month,DAY.day))
        overlay.from_date.setFocus()
        QTest.keyClick(overlay.from_date,Qt.Key.Key_Return)
        wait_until(qt_app,lambda:not overlay.is_loading and "PCRE" in overlay.status_label.text())
        assert overlay.result_count==0 and overlay.search_button.isEnabled()
        QTest.keyClick(overlay.author_edit,Qt.Key.Key_Escape)
        wait_until(qt_app,lambda:overlay.isHidden() and w.focusWidget() is w.workspace_page.details_panel.search_button)
        overlay=filters(w)
        assert overlay.author_edit.text()=="БОРИС" and overlay.from_check.isChecked()
        assert overlay.from_date.date()==QDate(DAY.year,DAY.month,DAY.day)
        overlay.reset_button.click()
        assert overlay.author_edit.text()=="" and not overlay.from_check.isChecked()
        assert overlay.result_count==0
    finally:
        monkeypatch.setattr(c._history_service,"search_commits",real)
        w.close()
