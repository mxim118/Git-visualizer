"""FR-HIST-11 through the real Qt window; tests only use disposable repositories."""

import threading
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.presentation.windows.main_window import MainWindow
from .test_gui_operation_flow import build_controller, wait_until


def show(qt_app, settings, path):
    window = MainWindow(build_controller(), settings)
    window.show()
    c = window._controller
    c.open_repository(str(path))
    wait_until(qt_app, lambda: c.workspace is not None and c.displayed_operation is not None)
    menu = window.workspace_page.graph_view.build_background_menu()
    assert [a.text() for a in menu.actions()] == ["Журнал HEAD"]
    menu.actions()[0].trigger()
    return window, window._reflog_dialog


def test_empty_retry_timeout_close_stale_and_responsiveness(qt_app, app_settings, make_repo, monkeypatch):
    path = make_repo(commits=0)
    window, d = show(qt_app, app_settings, path)
    c = window._controller
    try:
        wait_until(qt_app, lambda: d.status.text() == "Журнал пуст")
        assert not d.recover.isEnabled() and not d.more.isEnabled()
        window._open_reflog()
        assert window._reflog_dialog is d
        original = c._history_service.get_reflog_page
        def timeout(*args, **kwargs):
            raise GitTimeoutError(0.01, command=("git", "log"))
        monkeypatch.setattr(c._history_service, "get_reflog_page", timeout)
        d.refresh.click()
        wait_until(qt_app, lambda: "Превышено" in d.status.text())
        started = threading.Event()
        def slow(*args, **kwargs):
            started.set()
            time.sleep(0.55)
            return timeout()
        monkeypatch.setattr(c._history_service, "get_reflog_page", slow)
        d.refresh.click()
        wait_until(qt_app, started.is_set)
        fired = []
        QTimer.singleShot(30, lambda: fired.append(True))
        wait_until(qt_app, lambda: fired and d.loading)
        QTest.keyClick(d, Qt.Key.Key_Escape)
        assert window._reflog_dialog is None
        monkeypatch.setattr(c._history_service, "get_reflog_page", original)
        window._open_reflog()
        d2 = window._reflog_dialog
        wait_until(qt_app, lambda: d2.status.text() == "Журнал пуст")
        wait_until(qt_app, lambda: "reflog" not in c.active_task_names())
        assert d2.status.text() == "Журнал пуст"
        d2.close()
    finally:
        window.close()


def test_selection_copy_enter_cancel_confirm_busy_and_branch_refresh(qt_app, app_settings, make_repo, git, monkeypatch):
    path = make_repo(commits=2)
    window, d = show(qt_app, app_settings, path)
    c = window._controller
    try:
        wait_until(qt_app, lambda: d.table.topLevelItemCount() == 2)
        assert d.property('largeWindow') is True
        assert not hasattr(d, 'dismiss')
        assert d.table.hasFocus()
        d.table.setCurrentItem(d.table.topLevelItem(1))
        wanted = git(path,"rev-parse","HEAD^").strip()
        head = git(path,"rev-parse","HEAD").strip()
        d.copy.click()
        assert QApplication.clipboard().text() == wanted
        QTest.keyClick(d.table, Qt.Key.Key_Tab)
        assert d.copy.hasFocus()
        d.table.setFocus()
        monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("спасение", True))
        calls = []
        def cancel(box):
            assert "спасение" in box.text() and wanted in box.text()
            assert box.defaultButton() == box.button(QMessageBox.StandardButton.Cancel)
            calls.append(True)
            return QMessageBox.StandardButton.Cancel
        monkeypatch.setattr(QMessageBox, "exec", cancel)
        QTest.keyClick(d.table, Qt.Key.Key_Return)
        assert calls == [True] and not c.recovery_busy
        assert "спасение" not in git(path, "for-each-ref", "--format=%(refname)")
        monkeypatch.setattr(QMessageBox, "exec", lambda *_: QMessageBox.StandardButton.Ok)
        real = c._branch_service.create_recovery_branch
        writes = []
        def slow(*a, **kw):
            writes.append(kw)
            time.sleep(0.3)
            return real(*a, **kw)
        monkeypatch.setattr(c._branch_service, "create_recovery_branch", slow)
        d.recover.click()
        assert c.recovery_busy and not d.recover.isEnabled()
        d.recover.click()
        QTest.keyClick(d, Qt.Key.Key_Escape)
        assert d.isVisible() and not window.close()
        assert not c.clone_repository(source=str(path), destination=str(path.parent/'other'))
        c.close_repository()
        assert c.repository is not None
        wait_until(qt_app, lambda: not c.recovery_busy)
        assert "Создана" in d.status.text()
        assert writes == [{"name": "спасение", "oid": wanted}]
        assert git(path,"rev-parse","HEAD").strip() == head
        assert git(path,"rev-parse","refs/heads/спасение").strip() == wanted
        assert any(b.name == "спасение" for b in window.workspace_page.workspace_data.branches)
        d.close()
    finally:
        window.close()




def test_queued_refresh_supersedes_page_and_does_not_duplicate_more(qt_app, app_settings, make_repo, monkeypatch):
    from git_visualizer.application.services.history_service import ReflogPage
    from git_visualizer.domain.models.reflog import ReflogEntry

    path = make_repo()
    window, d = show(qt_app, app_settings, path)
    c = window._controller
    gate = threading.Event()
    entered = threading.Event()
    calls = []
    first = ReflogEntry(oid="a"*40, selector="unknown", subject="первая", timestamp=None)
    def pages(repository, *, skip=0, first=None):
        calls.append(skip)
        if skip:
            entered.set()
            assert gate.wait(5)
            raise AssertionError("устаревшая ошибка")
        return ReflogPage(entries=(anchor,)*100, has_more=True, offset=0)
    anchor = first
    try:
        wait_until(qt_app, lambda: d.table.topLevelItemCount() == 1)
        monkeypatch.setattr(c._history_service, "get_reflog_page", pages)
        d.refresh.click()
        wait_until(qt_app, lambda: d.table.topLevelItemCount() == 100)
        assert d.table.topLevelItem(99).text(0) == "HEAD@{99}"
        assert d.table.topLevelItem(0).text(2) == "unknown"
        d.more.click()
        wait_until(qt_app, entered.is_set)
        assert not c.request_reflog(d.view, more=True)
        for _ in range(3):
            d.refresh.click()
        gate.set()
        wait_until(qt_app, lambda: not d.loading)
        assert calls == [0, 100, 0] and d.status.text() == "Записей показано: 100"
        assert not c.prepare_recovery(d.view, "f"*40)
        d.close()
    finally:
        gate.set()
        window.close()


def test_unavailable_object_and_external_operation_guard(qt_app, app_settings, make_repo, git, monkeypatch):
    from git_visualizer.infrastructure.git.git_errors import ReflogCommitUnavailableError

    path = make_repo()
    window, d = show(qt_app, app_settings, path)
    c = window._controller
    try:
        wait_until(qt_app, lambda: d.table.topLevelItemCount() == 1)
        d.table.setCurrentItem(d.table.topLevelItem(0))
        monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("guard", True))
        monkeypatch.setattr(d, "_confirm", lambda *_: True)
        service = c._branch_service
        real = service.create_recovery_branch
        def vanished(*_, **__):
            raise ReflogCommitUnavailableError("Коммит больше недоступен")
        monkeypatch.setattr(service, "create_recovery_branch", vanished)
        d.recover.click()
        wait_until(qt_app, lambda: d.status.text() == "Коммит больше недоступен")
        monkeypatch.setattr(service, "create_recovery_branch", real)
        d.table.setCurrentItem(d.table.topLevelItem(0))
        head = git(path,"rev-parse","HEAD").strip()
        def external_merge(*_):
            (path/".git/MERGE_HEAD").write_text(head+"\n", encoding="ascii")
            return True
        monkeypatch.setattr(d, "_confirm", external_merge)
        d.recover.click()
        wait_until(qt_app, lambda: not c.recovery_busy)
        assert c.operation_state is not None and not d.recover.isEnabled()
        assert "refs/heads/guard" not in git(path, "for-each-ref", "--format=%(refname)")
        d.close()
    finally:
        window.close()


def test_reconcile_failure_blocks_retry_until_refresh(qt_app, app_settings, make_repo, monkeypatch):
    path = make_repo()
    window, d = show(qt_app, app_settings, path)
    c = window._controller
    try:
        wait_until(qt_app, lambda: d.table.topLevelItemCount() == 1)
        d.table.setCurrentItem(d.table.topLevelItem(0))
        monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("retry-test", True))
        monkeypatch.setattr(d, "_confirm", lambda *_: True)
        original = c._history_service.get_reflog_page
        def fail(*_, **__):
            raise GitTimeoutError(0.01, command=("git", "log"))
        monkeypatch.setattr(c._history_service, "get_reflog_page", fail)
        d.recover.click()
        wait_until(qt_app, lambda: c.recovery_read_failed)
        assert not d.recover.isEnabled() and "заблокирована" in d.status.text()
        monkeypatch.setattr(c._history_service, "get_reflog_page", original)
        d.refresh.click()
        wait_until(qt_app, lambda: not c.recovery_read_failed)
        assert "Состояние обновлено" in d.status.text()
        d.close()
    finally:
        window.close()
