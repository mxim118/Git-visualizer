"""Real branch menu and existing Git operation window; Qt offscreen."""

import threading
import time

from PySide6.QtCore import QTimer,Qt
from PySide6.QtTest import QTest

from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.presentation.windows.main_window import MainWindow
from .test_gui_operation_flow import build_controller,wait_until
from .test_rebase import setup


def open_review(qt_app,settings,path):
    w=MainWindow(build_controller(),settings)
    w.show()
    c=w._controller
    c.open_repository(str(path))
    wait_until(qt_app,lambda: c.workspace and c.displayed_operation and not c.is_loading)
    b=w.workspace_page.branches_panel
    assert b.select_branch("main")
    menu=b._create_local_branch_context_menu()
    assert b.rebase_action in menu.actions() and b.rebase_action.isEnabled()
    b.rebase_action.trigger()
    d=w._branch_review_dialog
    wait_until(qt_app,lambda:d.preview is not None)
    return w,d


def test_confirm_default_cancel_revalidate_and_open_stopped(qt_app,app_settings,make_repo,git,monkeypatch):
    p,top,base=setup(make_repo,git,conflict=True)
    w,d=open_review(qt_app,app_settings,p)
    c=w._controller
    try:
        assert d.cancel.isDefault() and d.cancel.hasFocus()
        assert top in d.details.text() and base in d.details.text() and "topic" in d.details.text()
        w._open_branch_rebase("refs/heads/main")
        assert w._branch_review_dialog is d
        QTest.keyClick(d,Qt.Key.Key_Return)
        assert w._branch_review_dialog is None and git(p,"rev-parse","HEAD").strip()==top
        b=w.workspace_page.branches_panel
        b.rebase_action.trigger()
        d=w._branch_review_dialog
        wait_until(qt_app,lambda: d.preview is not None)
        root=git(p,"rev-parse","main^").strip()
        git(p,"update-ref","refs/heads/main",root)
        d.apply.click()
        wait_until(qt_app,lambda: not c.confirmed_write_busy and d.preview and d.preview.onto_oid==root)
        assert not d.apply.isEnabled() and "Перенос не требуется" in d.status.text()
        assert git(p,"rev-parse","HEAD").strip()==top
        git(p,"update-ref","refs/heads/main",base)
        d.retry.click()
        wait_until(qt_app,lambda: d.preview and d.preview.onto_oid==base)
        real=c._branch_service.start_rebase
        calls=[]
        def slow(*args):
            calls.append(1)
            time.sleep(.45)
            return real(*args)
        monkeypatch.setattr(c._branch_service,"start_rebase",slow)
        d.apply.click(); d.apply.click()
        assert c.confirmed_write_busy and not w.close()
        QTest.keyClick(d,Qt.Key.Key_Escape)
        assert d.isVisible()
        c.close_repository()
        assert c.repository is not None
        wait_until(qt_app,lambda: not c.confirmed_write_busy and w.operation_dialog.isVisible())
        assert calls==[1] and c.operation_state.rebase.onto==base and w._branch_review_dialog is None
        assert git(p,"rev-parse","main").strip()==base
    finally:
        w.operation_dialog.close()
        w.close()


def test_timeout_latest_preview_esc_and_reconciliation_failure(qt_app,app_settings,make_repo,git,monkeypatch):
    p,top,base=setup(make_repo,git)
    w,d=open_review(qt_app,app_settings,p)
    c=w._controller
    try:
        real=c._branch_service.prepare_rebase
        calls=[]
        started=threading.Event()
        def slow(*args):
            calls.append(1)
            if len(calls)==1:
                started.set(); time.sleep(.55)
                raise GitTimeoutError(.01, command=("git","merge-base"))
            return real(*args)
        monkeypatch.setattr(c._branch_service,"prepare_rebase",slow)
        d.retry.click()
        wait_until(qt_app,started.is_set)
        fired=[]
        QTimer.singleShot(20,lambda:fired.append(True))
        d.retry.click();d.retry.click()
        wait_until(qt_app,lambda:fired and d.preview is None)
        wait_until(qt_app,lambda:d.preview is not None)
        assert len(calls)==2 and "Превышено" not in d.status.text()
        def timed(*a,**kw):
            raise GitTimeoutError(.01,command=("git","rebase"))
        monkeypatch.setattr(c._branch_service,"prepare_rebase",timed)
        d.retry.click()
        wait_until(qt_app,lambda:"Превышено" in d.status.text())
        d.retry.click()
        QTest.keyClick(d,Qt.Key.Key_Escape)
        assert w._branch_review_dialog is None
        monkeypatch.setattr(c._branch_service,"prepare_rebase",real)
        w._open_branch_rebase("refs/heads/main")
        d=w._branch_review_dialog
        wait_until(qt_app,lambda:d.preview is not None)
        getter=c._history_service.get_reflog_page
        monkeypatch.setattr(c._history_service,"get_reflog_page",timed)
        d.apply.click()
        wait_until(qt_app,lambda: c.recovery_read_failed and not c.confirmed_write_busy)
        head=git(p,"rev-parse","HEAD").strip()
        assert head!=top and not d.apply.isEnabled() and "заблокирована" in d.status.text()
        monkeypatch.setattr(c._history_service,"get_reflog_page",getter)
        c.refresh()
        wait_until(qt_app,lambda:not c.recovery_read_failed and not c.recovery_busy)
        d.retry.click()
        wait_until(qt_app,lambda:d.preview is not None)
        assert d.preview.unnecessary and not d.apply.isEnabled() and git(p,"rev-parse","HEAD").strip()==head
        d.close()
    finally:
        w.close()
