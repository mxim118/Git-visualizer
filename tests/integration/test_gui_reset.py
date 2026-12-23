"""Real GraphView → Reset → refresh; all writes target disposable repositories."""

import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from git_visualizer.domain.models.reset import ResetMode
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.presentation.windows.main_window import MainWindow
from .test_gui_operation_flow import build_controller, wait_until


def show(qt_app, settings, path, oid):
    w=MainWindow(build_controller(),settings)
    w.show()
    c=w._controller
    c.open_repository(str(path))
    wait_until(qt_app,lambda: c.workspace and c.displayed_operation and not c.is_loading)
    menu=w.workspace_page.graph_view.build_commit_menu(oid)
    action=next(a for a in menu.actions() if a.objectName()=="graph_reset_commit")
    assert action.isEnabled()
    action.trigger()
    qt_app.processEvents()
    assert w._reset_dialog is not None
    return w,w._reset_dialog


def test_graph_hard_confirmation_and_reload(qt_app,app_settings,make_repo,git,monkeypatch):
    path=make_repo(commits=2)
    tip=git(path,"rev-parse","HEAD").strip()
    target=git(path,"rev-parse","HEAD^").strip()
    w,d=show(qt_app,app_settings,path,target)
    c=w._controller
    try:
        assert d.mode.hasFocus() and not d.apply.isEnabled()
        w._open_reset(tip)
        assert w._reset_dialog is d and d.oid==target
        d.mode.setCurrentIndex(3)
        wait_until(qt_app,lambda: d.preview is not None)
        assert target in d.details.toPlainText() and tip in d.details.toPlainText()
        d.word.setText("hard")
        assert not d.apply.isEnabled()
        d.word.setText("HARD")
        def cancel(box):
            assert box.defaultButton()==box.button(QMessageBox.StandardButton.Cancel)
            return QMessageBox.StandardButton.Cancel
        monkeypatch.setattr(QMessageBox,"exec",cancel)
        d.apply.click()
        assert git(path,"rev-parse","HEAD").strip()==tip
        QTest.keyClick(d,Qt.Key.Key_Escape)
        assert w._reset_dialog is None and not c.reset_busy
        w._open_reset(target)
        d=w._reset_dialog
        d.mode.setCurrentIndex(3)
        wait_until(qt_app,lambda: d.preview is not None)
        (path/"file1.txt").write_bytes(b"changed")
        monkeypatch.setattr(d,"confirm",lambda *_:True)
        d.word.setText("HARD")
        d.apply.click()
        wait_until(qt_app,lambda: not c.reset_busy and d.preview is not None)
        assert not d.word.text() and not d.apply.isEnabled() and git(path,"rev-parse","HEAD").strip()==tip
        real=c._commit_service.reset
        def delayed(*a,**kw):
            time.sleep(.3)
            return real(*a,**kw)
        monkeypatch.setattr(c._commit_service,"reset",delayed)
        d.word.setText("HARD"); d.apply.click()
        assert c.reset_busy and not d.apply.isEnabled() and not w.close()
        QTest.keyClick(d,Qt.Key.Key_Escape)
        assert d.isVisible()
        c.close_repository()
        assert c.repository is not None
        wait_until(qt_app,lambda: not c.reset_busy)
        assert "Сброс выполнен" in d.status.text() and c.repository.head_commit==target
        assert git(path,"rev-parse","HEAD@{1}").strip()==tip and not (path/"file1.txt").exists()
        d.close()
    finally:
        w.close()


def test_read_failure_blocks_write_until_refresh(qt_app,app_settings,make_repo,git,monkeypatch):
    path=make_repo(commits=2)
    target=git(path,"rev-parse","HEAD^").strip()
    w,d=show(qt_app,app_settings,path,target)
    c=w._controller
    try:
        d.mode.setCurrentIndex(2)
        wait_until(qt_app,lambda: d.preview is not None)
        real=c._history_service.get_reflog_page
        def fail(*_,**__):
            raise GitTimeoutError(.01, command=("git","log"))
        monkeypatch.setattr(c._history_service,"get_reflog_page",fail)
        monkeypatch.setattr(d,"confirm",lambda *_:True)
        d.apply.click()
        wait_until(qt_app,lambda:c.recovery_read_failed)
        assert not d.apply.isEnabled() and "заблокирована" in d.status.text()
        assert git(path,"rev-parse","HEAD").strip()==target
        old_reflog=git(path,"reflog","-1","--format=%gD:%gs")
        monkeypatch.setattr(c._history_service,"get_reflog_page",real)
        c.refresh()
        wait_until(qt_app,lambda: not c.recovery_read_failed and not c.recovery_busy)
        d.retry.click()
        wait_until(qt_app,lambda:d.preview and d.preview.head==target)
        assert git(path,"reflog","-1","--format=%gD:%gs")==old_reflog
        d.close()
    finally:
        w.close()


def test_supersede_late_error_timeout_retry_and_same_head(qt_app,app_settings,make_repo,git,monkeypatch):
    path=make_repo()
    target=git(path,"rev-parse","HEAD").strip()
    w,d=show(qt_app,app_settings,path,target)
    c=w._controller
    try:
        real=c._commit_service.prepare_reset
        def timed(*a):
            raise GitTimeoutError(.01, command=("git","reset","preview"))
        monkeypatch.setattr(c._commit_service,"prepare_reset",timed)
        d.mode.setCurrentIndex(1)
        wait_until(qt_app,lambda:"Превышено" in d.status.text())
        started=threading.Event()
        calls=[]
        def slow(*args):
            calls.append(args[-1])
            if len(calls)==1:
                started.set();time.sleep(.55);return timed()
            return real(*args)
        monkeypatch.setattr(c._commit_service,"prepare_reset",slow)
        d.retry.click()
        wait_until(qt_app,started.is_set)
        fired=[]
        QTimer.singleShot(20,lambda:fired.append(True))
        d.mode.setCurrentIndex(3);d.mode.setCurrentIndex(2)
        wait_until(qt_app,lambda: fired and d.preview is None)
        wait_until(qt_app,lambda: d.preview and d.preview.mode is ResetMode.MIXED)
        assert calls==[ResetMode.SOFT,ResetMode.MIXED] and d.apply.isEnabled()
        d.mode.setCurrentIndex(1)
        wait_until(qt_app,lambda:d.preview and d.preview.mode is ResetMode.SOFT)
        assert not d.apply.isEnabled()
        d.mode.setCurrentIndex(3)
        QTest.keyClick(d,Qt.Key.Key_Escape)
        w._open_reset(target)
        d=w._reset_dialog
        wait_until(qt_app,lambda:"reset-preview" not in c.active_task_names())
        assert not d.preview and not d.apply.isEnabled()
        d.close()
    finally:
        w.close()
