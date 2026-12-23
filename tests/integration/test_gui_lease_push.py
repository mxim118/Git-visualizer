"""Real Qt branch menu → service → local bare remote; never uses user's remotes."""

import threading
import time

import pytest
from PySide6.QtCore import QTimer,Qt
from PySide6.QtTest import QTest

from git_visualizer.infrastructure.git.git_errors import GitOutputParseError,GitTimeoutError
from git_visualizer.presentation.windows.main_window import MainWindow
from .test_gui_operation_flow import build_controller,wait_until
from .test_lease_push import pair,refs
from .test_remote_operations import commit_file


def open_lease(qt_app,settings,path):
    w=MainWindow(build_controller(),settings)
    w.show()
    c=w._controller
    c.open_repository(str(path))
    wait_until(qt_app,lambda: c.workspace and c.displayed_operation and not c.is_loading)
    b=w.workspace_page.branches_panel
    assert b.select_branch("main")
    menu=b._create_local_branch_context_menu()
    assert b.lease_action in menu.actions() and b.lease_action.isEnabled()
    b.lease_action.trigger()
    d=w._branch_review_dialog
    wait_until(qt_app,lambda:d.preview is not None)
    return w,d


@pytest.mark.parametrize("case",["update","equal","stale_equal"])
def test_distinct_outcome_no_implicit_fetch_retry_or_duplicate(qt_app,app_settings,tmp_path,make_repo,git,monkeypatch,case):
    local,peer,bare,_,b=pair(tmp_path,git,make_repo)
    ctip=b if case=="equal" else commit_file(git,local,"local","source")
    if case=="stale_equal":
        git(peer,"fetch","-q",str(local),"refs/heads/main")
        git(peer,"push","-q","origin",ctip+":refs/heads/main")
    w,d=open_lease(qt_app,app_settings,local)
    c=w._controller
    try:
        assert d.cancel.isDefault() and d.cancel.hasFocus()
        assert ctip in d.details.text() and b in d.details.text() and "origin" in d.details.text()
        assert d.preview.expected_oid==b and not d.apply.isEnabled()
        w._open_branch_review("refs/heads/main","lease_push")
        assert w._branch_review_dialog is d
        QTest.keyClick(d,Qt.Key.Key_Escape)
        assert w._branch_review_dialog is None
        w._open_branch_review("refs/heads/main","lease_push")
        d=w._branch_review_dialog
        wait_until(qt_app,lambda:d.preview is not None)
        d.word.setText("Main")
        assert not d.apply.isEnabled()
        d.word.setText("main")
        assert d.apply.isEnabled()
        send=c._remote_service.send_lease
        calls=[]
        def slow(*args,**kwargs):
            calls.append(args[1])
            time.sleep(.25)
            return send(*args,**kwargs)
        monkeypatch.setattr(c._remote_service,"send_lease",slow)
        d.apply.click(); d.apply.click()
        assert c.confirmed_write_busy and not w.close()
        QTest.keyClick(d,Qt.Key.Key_Escape)
        c.close_repository()
        assert d.isVisible() and c.repository is not None
        wait_until(qt_app,lambda:not c.confirmed_write_busy)
        want=("Удалённая ветка обновлена." if case=="update" else "На удалённой ветке уже этот коммит; ничего не отправлено.")
        assert d.status.text()==want and not d.apply.isEnabled() and not d.word.text()
        assert len(calls)==1 and calls[0].expected_oid==b and refs(git,bare)["refs/heads/main"]==ctip
        d.close()
    finally:
        w.close()


def test_timeout_malformed_response_stale_view_and_recovery(qt_app,app_settings,tmp_path,make_repo,git,monkeypatch):
    local,_,bare,_,_=pair(tmp_path,git,make_repo)
    w,d=open_lease(qt_app,app_settings,local)
    c=w._controller
    try:
        real=c._remote_service.prepare_lease
        started=threading.Event()
        calls=[]
        def wait(*args):
            calls.append(1)
            if len(calls)==1:
                started.set();time.sleep(.55);raise GitTimeoutError(.01,command=("git","config"))
            return real(*args)
        monkeypatch.setattr(c._remote_service,"prepare_lease",wait)
        d.retry.click()
        wait_until(qt_app,started.is_set)
        fired=[]
        QTimer.singleShot(20,lambda:fired.append(True))
        d.retry.click();d.retry.click()
        wait_until(qt_app,lambda:fired and d.preview is None)
        QTest.keyClick(d,Qt.Key.Key_Escape)
        w._open_branch_review("refs/heads/main","lease_push")
        d=w._branch_review_dialog
        wait_until(qt_app,lambda:d.preview is not None)
        before=refs(git,bare)
        send_calls=[]
        def timeout(*args,**kwargs):
            send_calls.append(1)
            raise GitTimeoutError(.01,command=("git","push"))
        monkeypatch.setattr(c._remote_service,"send_lease",timeout)
        d.word.setText("main");d.apply.click()
        wait_until(qt_app,lambda:not c.confirmed_write_busy)
        assert "Исход отправки неизвестен" in d.status.text() and send_calls==[1] and not d.apply.isEnabled()
        def malformed(*args,**kwargs):
            send_calls.append(1)
            raise GitOutputParseError("bad porcelain",command=("git","push"))
        monkeypatch.setattr(c._remote_service,"send_lease",malformed)
        d.retry.click()
        wait_until(qt_app,lambda:d.preview is not None)
        assert not d.word.text()
        d.word.setText("main");d.apply.click()
        wait_until(qt_app,lambda:not c.confirmed_write_busy)
        assert "неоднозначен" in d.status.text() and send_calls==[1,1]
        assert refs(git,bare)==before
        d.close()
    finally:
        w.close()
