"""Accepted shell teardown detaches the proven app-wide Qt subscriptions."""
from collections import Counter

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from git_visualizer.main import build_main_window
from git_visualizer.presentation.windows.action_registry import ActionRegistry
from git_visualizer.presentation.workers.auto_fetch import AutoFetchCoordinator
from git_visualizer.presentation.workers.auto_refresh import LocalRefreshCoordinator
from .test_gui_main_flow import wait_until


def test_repeated_closed_shells_have_no_global_filters_or_late_callbacks(qt_app, app_settings, monkeypatch):
    app_settings.set_auto_refresh_enabled(False)
    probe = QWidget()
    tracked = set()
    counts = Counter()
    measuring = False
    late = []

    for cls, key in ((ActionRegistry,"action"),(AutoFetchCoordinator,"fetch")):
        original = cls.eventFilter
        def event(self, watched, e, *, original=original, key=key):
            if measuring and watched is probe and id(self) in tracked:
                counts[key] += 1
            return original(self, watched, e)
        monkeypatch.setattr(cls, "eventFilter", event)
    for cls,key in ((AutoFetchCoordinator,"fetch_visibility"),(LocalRefreshCoordinator,"refresh_visibility")):
        original=cls._visibility_changed
        def visibility(self,*args,original=original,key=key):
            if measuring and id(self) in tracked:
                counts[key]+=1
            return original(self,*args)
        monkeypatch.setattr(cls,"_visibility_changed",visibility)

    def sample():
        nonlocal measuring
        counts.clear()
        measuring=True
        try:
            for _ in range(20):
                QCoreApplication.sendEvent(probe, QEvent(QEvent.Type.User))
            qt_app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
        finally:
            measuring=False
        return dict(counts)

    owners=[]
    try:
        # Keep the closed wrappers deliberately alive to test actual close,
        # not automatic QObject destruction or test fixture garbage collection.
        for _ in range(4):
            shell=build_main_window(app_settings)
            owners.append(shell)
            tracked.update(id(obj) for obj in (shell.action_registry,shell.auto_fetch_coordinator,shell.refresh_coordinator))
            shell.show()
            wait_until(qt_app,lambda:not shell.runner.active_tasks(),timeout=30)
            result=sample()
            assert result=={"action":20,"fetch":20,"fetch_visibility":1,"refresh_visibility":1}
            auto=shell.auto_fetch_coordinator
            refresh=shell.refresh_coordinator
            actions=shell.action_registry
            auto._defer(250,lambda:late.append("network retry"))
            auto.visibility_timer.start(250)
            refresh.visibility_timer.start(250)
            actions.schedule_sync()
            assert shell.close() and not shell.isVisible()
            assert shell._accepted_close and actions._closed and auto.closed and refresh.closed
            assert not auto._deferred and not auto.timer.isActive() and not auto.refresh_timer.isActive()
            assert not auto.visibility_timer.isActive() and not refresh.visibility_timer.isActive()
            assert not refresh.timer.isActive() and not refresh.poll.isActive()
            assert not refresh.watcher.files() and not refresh.watcher.directories()
            assert not actions._sync_timer.isActive()
            assert sample()=={}
        QTest.qWait(300)
        assert not late and sample()=={}
    finally:
        for shell in owners:
            if isValid(shell) and not shell.runner.active_tasks():
                if shell.isVisible():
                    shell.close()
                if shell._accepted_close:
                    shell.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        qt_app.processEvents()
        assert sample()=={}
        probe.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
