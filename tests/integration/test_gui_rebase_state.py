"""FR-GITOPS-04 from main Changes panel, using native Qt offscreen + disposable Git."""

import threading
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from git_visualizer.application.errors import OperationNotAvailableError
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.presentation.windows.main_window import MainWindow

from .test_gui_operation_flow import open_window, wait_until


def shown(qt_app, win):
    win.workspace_page.changes_panel.operation_button.click()
    dialog = win.operation_dialog
    wait_until(qt_app, lambda: dialog.isVisible() and dialog.skip_operation_button.isEnabled(), timeout=45)
    return dialog


def test_rebase_dialog_mark_continue_next_conflict_no_double_write_abort(qt_app, app_settings, stopped_rebase, git, monkeypatch):
    path, _, names, original, _ = stopped_rebase()
    errors = []
    monkeypatch.setattr(MainWindow, "_show_error", lambda self, title, error: errors.append(error))
    window = open_window(qt_app, app_settings, path)
    ctrl = window.controller
    try:
        dialog = shown(qt_app, window)
        assert "Шаг 1 из 2" in dialog.operation_title_label.text()
        assert "topic" in dialog.operation_title_label.text()
        assert dialog.conflicts_tree.topLevelItem(0).text(0) == names[0]
        assert not dialog.continue_operation_button.isEnabled()
        assert window.workspace_page.changes_panel.writes_blocked
        # The safe default can receive keyboard focus; Escape dismisses, not aborts.
        assert dialog.conflicts_tree.hasFocus()
        QTest.keyClick(dialog, Qt.Key.Key_Tab)
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert not dialog.isVisible() and ctrl.operation_state.rebase.number == 1
        dialog = shown(qt_app, window)
        (path / names[0]).write_bytes(b"resolved from UI\n")
        dialog.conflicts_tree.setCurrentItem(dialog.conflicts_tree.topLevelItem(0))
        dialog.mark_resolved_button.click()
        wait_until(qt_app, dialog.continue_operation_button.isEnabled, timeout=45)
        questions = []
        yes = [False]
        def confirm(box):
            questions.append((box.defaultButton() == box.button(QMessageBox.StandardButton.No),
                              box.informativeText(), box.detailedText()))
            return QMessageBox.StandardButton.Yes if yes[0] else QMessageBox.StandardButton.No
        def press_safe_default():
            box = qt_app.activeModalWidget()
            if isinstance(box, QMessageBox):
                confirm(box)
                QTest.keyClick(box, Qt.Key.Key_Return)
        QTimer.singleShot(0, press_safe_default)
        dialog.continue_operation_button.click()
        monkeypatch.setattr(QMessageBox, "exec", confirm)
        assert questions[-1][0] and "git -c core.editor=true rebase --continue" in questions[-1][2]
        assert not ctrl.rebase_write_busy
        yes[0] = True
        started = threading.Event()
        real = ctrl._operation_service.continue_operation
        def delayed(*args, **kwargs):
            started.set()
            time.sleep(.5)
            return real(*args, **kwargs)
        monkeypatch.setattr(ctrl._operation_service, "continue_operation", delayed)
        outcomes = []
        ctrl.operation_action_succeeded.connect(outcomes.append)
        dialog.continue_operation_button.click()
        assert ctrl.rebase_write_busy and not dialog.continue_operation_button.isEnabled()
        assert not ctrl.continue_operation(expected_kind=ctrl.operation_state.kind)
        ctrl.close_repository()
        ctrl.open_repository(str(path.parent))
        assert ctrl.repository.path == path
        dialog.reject()
        assert not window.close() and dialog.isVisible()
        ticks = []
        QTimer.singleShot(30, lambda: ticks.append(ctrl.rebase_write_busy))
        wait_until(qt_app, lambda: bool(ticks))
        assert ticks == [True]
        wait_until(qt_app, lambda: not ctrl.rebase_write_busy and ctrl.operation_state is not None
                   and ctrl.operation_state.rebase.number == 2, timeout=65)
        assert started.is_set() and outcomes == ["rebase-next-conflict"] and not errors
        assert dialog.isVisible() and "Шаг 2 из 2" in dialog.operation_title_label.text()
        assert dialog.conflicts_tree.topLevelItem(0).text(0) == names[1]
        dialog.abort_operation_button.click()
        assert questions[-1][0] and "весь перенос" in questions[-1][1]
        assert "git rebase --abort" in questions[-1][2]
        wait_until(qt_app, lambda: not ctrl.rebase_write_busy and ctrl.operation_state is None, timeout=65)
        assert not dialog.isVisible() and not errors
        assert git(path, "rev-parse", "HEAD").strip() == original
    finally:
        window.close()


def test_stale_confirmation_and_late_error_from_closed_view(qt_app, app_settings, stopped_rebase, monkeypatch):
    path, _, names, _, _ = stopped_rebase()
    errors = []
    monkeypatch.setattr(MainWindow, "_show_error", lambda self, title, error: errors.append(error))
    window = open_window(qt_app, app_settings, path)
    ctrl = window.controller
    try:
        dialog = shown(qt_app, window)
        def confirm(confirmation):
            assert "git rebase --skip" in confirmation.details
            (path / names[0]).write_bytes(b"external edit during confirmation\n")
            return True
        monkeypatch.setattr(window, "_confirm_operation", confirm)
        dialog.skip_operation_button.click()
        wait_until(qt_app, lambda: bool(errors) and not ctrl.rebase_write_busy, timeout=65)
        assert isinstance(errors[0], OperationNotAvailableError)
        assert (path / names[0]).read_bytes() == b"external edit during confirmation\n"
        assert ctrl.operation_state.rebase.number == 1
        called, release = threading.Event(), threading.Event()
        original_read = ctrl._load_changes_with_revert_availability
        def late_read(repository):
            called.set()
            release.wait(5)
            raise GitTimeoutError(timeout=.1)
        monkeypatch.setattr(ctrl, "_load_changes_with_revert_availability", late_read)
        dialog.refresh_button.click()
        wait_until(qt_app, called.is_set)
        dialog.close_button.click()
        assert not dialog.isVisible()
        release.set()
        wait_until(qt_app, lambda: not ctrl._runner.active_tasks(), timeout=45)
        assert len(errors) == 1 and not dialog.isVisible()
        monkeypatch.setattr(ctrl, "_load_changes_with_revert_availability", original_read)
        assert shown(qt_app, window).skip_operation_button.isEnabled()
        # A failed write followed by a failed HEAD refresh cannot re-enable another write.
        def timed_out(*_args, **_kwargs):
            raise GitTimeoutError(timeout=.1)
        def failed_reload(*_args, **_kwargs):
            raise OSError("fixture: workspace read failed")
        monkeypatch.setattr(ctrl._operation_service, "skip_operation", timed_out)
        monkeypatch.setattr(ctrl, "_open_and_load", failed_reload)
        monkeypatch.setattr(window, "_confirm_operation", lambda _c: True)
        dialog.skip_operation_button.click()
        wait_until(qt_app, lambda: len(errors) >= 3 and not ctrl.rebase_write_busy)
        assert any(isinstance(error, GitTimeoutError) for error in errors)
        assert ctrl.operation_state.kind.value == "unknown"
        assert not ctrl.skip_operation() and window.workspace_page.changes_panel.writes_blocked
        assert ctrl.refresh()
        wait_until(qt_app, lambda: ctrl.operation_state and ctrl.operation_state.rebase is not None, timeout=45)
        assert ctrl.operation_state.rebase.number == 1
    finally:
        window.close()
