"""One opt-in timer and network in-flight slot for all repository tabs."""
import math
import time
from threading import Event
from dataclasses import replace

from PySide6.QtCore import QObject, QEvent, QTimer, Qt
from PySide6.QtWidgets import QApplication, QDialog

from git_visualizer.domain.models.auto_fetch import (
    AutoFetchConsent, AutoFetchOutcome, AutoFetchResult,
    DEFAULT_FETCH_INTERVAL, FETCH_INTERVALS,
)
from git_visualizer.domain.models.git_journal import GitCommandSource


_PAUSE_TEXT = {
    AutoFetchOutcome.RECONFIRM: "Назначение или конфигурация не подтверждены. Требуется новое согласие; используйте ручной Fetch.",
    AutoFetchOutcome.TIMEOUT: "Таймаут. Повтор только после «Возобновить».",
    AutoFetchOutcome.AUTH: "Требуется авторизация. Используйте ручной Fetch; автоматический приостановлен.",
    AutoFetchOutcome.NETWORK: "Сетевой сбой или remote недоступен. Повтор только после «Возобновить».",
    AutoFetchOutcome.ERROR: "Не удалось подтвердить результат. Повтор только после «Возобновить».",
}


class FetchSchedule:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.due = None

    def reset(self, interval=None):
        self.due = self.clock() + interval * 60 if interval is not None else None

    def delay(self):
        return None if self.due is None else max(0.0, self.due - self.clock())


class AutoFetchCoordinator(QObject):
    def __init__(self, host, settings, *, clock=time.monotonic):
        super().__init__(host)
        self.host, self.settings = host, settings
        self.pane = None
        self.visible = False
        self.closed = False
        self.schedule = FetchSchedule(clock)
        self._inflight = None
        self._permit = None
        self._configuring = {}
        self._refresh_pending = set()
        self._deferred = set()
        self.visibility_timer = QTimer(self)
        self.visibility_timer.setSingleShot(True)
        self.visibility_timer.timeout.connect(self._visibility_changed)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._attempt)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self._refresh_after_fetch)
        QApplication.instance().installEventFilter(self)
        QApplication.instance().applicationStateChanged.connect(self._visibility_changed)

    def _revoke(self):
        if self._permit is not None:
            self._permit.clear()

    def eventFilter(self, watched, event):
        if self.closed:
            return False
        if event.type() == QEvent.Type.Show and isinstance(watched, QDialog):
            pane = self.pane
            if watched.isModal() or (pane is not None and watched in (pane._branch_review_dialog, pane._reset_dialog)):
                self._revoke()
        if watched is self.host and event.type() in (
            QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.WindowActivate,
            QEvent.Type.WindowDeactivate, QEvent.Type.WindowStateChange,
        ):
            self.visibility_timer.start(0)
        return False

    def _visibility_changed(self, *_):
        if self.closed:
            return
        self.set_visible(self.host.isVisible() and not self.host.isMinimized() and
                         QApplication.applicationState() == Qt.ApplicationState.ApplicationActive)

    def set_visible(self, visible):
        if self.closed or self.visible == visible:
            return
        self.visible = visible
        if not visible:
            self._revoke()
        self._reset()

    def activate(self, pane):
        if self.closed:
            return
        self._refresh_pending.intersection_update(self.host.panes)
        if pane is self.pane:
            return
        self._revoke()
        self.pane = pane
        self._reset()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.visible = False
        self._revoke()
        self.timer.stop()
        self.refresh_timer.stop()
        self.visibility_timer.stop()
        for timer in self._deferred:
            timer.stop()
            timer.deleteLater()
        self._deferred.clear()
        self.schedule.reset()
        self._configuring.clear()
        self._refresh_pending.clear()
        self.pane = None
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
            app.applicationStateChanged.disconnect(self._visibility_changed)

    def _defer(self, delay, callback):
        if self.closed:
            return
        timer = QTimer(self)
        timer.setSingleShot(True)
        self._deferred.add(timer)

        def deliver():
            self._deferred.discard(timer)
            timer.deleteLater()
            if not self.closed:
                callback()

        timer.timeout.connect(deliver)
        timer.start(delay)

    def _record(self, pane):
        location = pane.controller.location if pane is not None else None
        if location is None:
            return None
        return self.settings.auto_fetch_consent(str(location.worktree.path))

    @staticmethod
    def _names(pane):
        workspace = pane.controller.workspace
        return tuple(r.name for r in workspace.remotes) if workspace is not None else None

    def _status(self, pane, text, *, error=False, transient=False):
        if self.closed or pane not in self.host.panes:
            return
        pane.statusBar().showMessage(text,2500 if transient else 0)
        pane.workspace_page.top_bar.show_remote_result(
            text, short_text="Авто-Fetch: пауза" if error else "Авто-Fetch завершён" if transient else "Авто-Fetch",
            error=error,transient=transient,
        )

    def _pause(self, pane, record, reason):
        if self._record(pane) == record:
            self.settings.set_auto_fetch_consent(record.pause(reason))
            self.settings.sync()
        self._status(pane, "Авто-Fetch: " + _PAUSE_TEXT[reason], error=True)

    def _consent(self, pane):
        record = self._record(pane)
        location = pane.controller.location if pane is not None else None
        if record is None or location is None or pane in self._configuring:
            return None
        if not record.matches(location):
            if record.paused is not AutoFetchOutcome.RECONFIRM:
                self._pause(pane, record, AutoFetchOutcome.RECONFIRM)
            return None
        names = self._names(pane)
        if names is not None and record.remote not in names:
            if record.paused is not AutoFetchOutcome.RECONFIRM:
                self._pause(pane, record, AutoFetchOutcome.RECONFIRM)
            return None
        return record if record.paused is None else None

    def configuration_changed(self, pane):
        """An observed remote configuration edit invalidates consent for shared refs."""
        if self.closed:
            return
        location = pane.controller.location
        if location is None:
            return
        affected = False
        for owner in self.host.panes:
            loc = owner.controller.location
            if loc is None or loc.common_dir.key != location.common_dir.key:
                continue
            record = self._record(owner)
            if record is not None and record.paused is not AutoFetchOutcome.RECONFIRM:
                self._pause(owner, record, AutoFetchOutcome.RECONFIRM)
                affected = affected or owner is self.pane
        if affected:
            self._revoke()
            self._reset()

    def observe_remotes(self, pane):
        # The displayed remote list can lag a freshly confirmed destination.
        # Missing remote/identity is immediately actionable; URL/config proof
        # comes only from the actual fresh preflight, not a stale UI diff.
        if not self.closed:
            self._consent(pane)

    def settings_context(self, pane):
        if self.closed:
            return {}
        location = pane.controller.location
        if location is None or pane not in self.host.panes:
            return {}
        record = self._record(pane)
        matched = record is not None and record.matches(location)
        names = self._names(pane) or ()
        status = ""
        if record is not None:
            if not matched or record.remote not in names:
                status = _PAUSE_TEXT[AutoFetchOutcome.RECONFIRM]
            elif record.paused is not None:
                status = _PAUSE_TEXT[record.paused]
            else:
                status = "Включено. Первый запуск после полного интервала."
        return dict(auto_fetch_remotes=names, auto_fetch_record=record if matched else None,
                    auto_fetch_status=status)

    def configure(self, pane, choice):
        """Apply explicit Save/Resume from this pane, never from a hidden owner."""
        if self.closed or pane not in self.host.panes or pane is not self.pane or choice is None:
            return
        enabled, remote, interval, resume = choice
        location = pane.controller.location
        if location is None:
            return
        path = str(location.worktree.path)
        existing = self._record(pane)
        if not enabled:
            self._revoke()
            self._configuring.pop(pane, None)
            self.settings.remove_auto_fetch_consent(path)
            self.settings.sync()
            pane.statusBar().showMessage("Автоматический Fetch выключен.")
            self._reset()
            return
        if interval not in FETCH_INTERVALS or remote not in (self._names(pane) or ()):
            pane.action_problem("Выбранный remote или интервал больше недоступен. Проверьте настройки авто-Fetch.")
            return
        same = existing is not None and existing.matches(location) and existing.remote == remote
        if (same and existing.interval == interval and not resume
                and existing.paused is not AutoFetchOutcome.RECONFIRM):
            return
        if same and existing.paused is not None and existing.paused is not AutoFetchOutcome.RECONFIRM and not resume:
            # Changing interval alone must not silently resume failed transport.
            self.settings.set_auto_fetch_consent(replace(existing, interval=interval))
            self.settings.sync()
            self._reset()
            return

        self._revoke()
        token = object()
        self._configuring[pane] = token
        self._reset()

        def current():
            return (not self.closed and pane in self.host.panes and self._configuring.get(pane) is token
                    and pane.controller.location == location)

        def finish():
            if self._configuring.get(pane) is token:
                del self._configuring[pane]
                self._reset()

        def failed():
            if current():
                old = self._record(pane)
                if old is not None:
                    self._pause(pane, old, AutoFetchOutcome.RECONFIRM)
                else:
                    self._status(pane, "Авто-Fetch не включён: используйте ручной Fetch.", error=True)
                pane.action_problem("Безопасность назначения не подтверждена. Проверьте настройки или используйте ручной Fetch.", title="Авто-Fetch не включён")
            finish()

        def checked(evidence):
            if not current() or pane is not self.pane:
                finish()
                return
            if QApplication.activeModalWidget() is not None:
                self._defer(100, lambda: checked(evidence))
                return
            old = self._record(pane)
            same_evidence = (old is not None and old.matches(location) and old.remote == remote
                             and old.fingerprint == evidence.fingerprint
                             and old.paused is not AutoFetchOutcome.RECONFIRM)
            if not same_evidence:
                if old is not None:
                    self._pause(pane, old, AutoFetchOutcome.RECONFIRM)
                accepted = self.host._confirm(
                    "Включить автоматический Fetch?",
                    f"Разрешить фоновый Fetch remote «{remote}» для этой рабочей копии?\n"
                    f"Транспорт: {evidence.transport}. Возможны сетевые обращения; "
                    "изменятся remote-tracking refs, FETCH_HEAD и хранилище объектов. "
                    "Pull, Push, Prune и теги автоматически не выполняются. "
                    "Первый запуск после полного интервала.",
                )
                if not accepted or not current() or pane is not self.pane:
                    finish()
                    return
            self.settings.set_auto_fetch_consent(AutoFetchConsent(
                location=location, remote=remote, fingerprint=evidence.fingerprint,
                interval=interval,
            ))
            self.settings.sync()
            self._status(pane, "Авто-Fetch включён. Первый запуск после полного интервала.")
            finish()

        def begin_inspection():
            if not current() or pane is not self.pane:
                finish()
                return
            # A local refresh or another common-directory reservation may have
            # won the slot after Save. This is contention, not changed consent.
            if (QApplication.activeModalWidget() is None
                    and pane.controller.inspect_auto_fetch(remote, on_checked=checked, on_failed=failed)):
                return
            pane.statusBar().show_important_message("Проверка назначения авто-Fetch ожидает завершения текущей задачи…")
            self._defer(250, begin_inspection)

        begin_inspection()

    def _reset(self):
        self.timer.stop()
        self.refresh_timer.stop()
        consent = self._consent(self.pane) if self.visible and not self.closed else None
        self.schedule.reset(consent.interval if consent is not None else None)
        self._arm()
        self._arm_refresh()

    def _arm(self, minimum=0):
        delay = self.schedule.delay()
        if delay is not None and self.visible and not self.closed:
            self.timer.start(max(1, math.ceil(max(delay, minimum) * 1000)))

    def _blocked(self, pane):
        return (QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None
                or any(d is not None and d.isVisible() for d in (pane._branch_review_dialog, pane._reset_dialog))
                or pane.controller.operation_state is not None or pane.controller.write_in_progress)

    def _attempt(self):
        pane = self.pane
        if (not self.visible or self.closed or not self.host.isVisible() or self.host.isMinimized()
                or pane is None or pane not in self.host.panes):
            return
        consent = self._consent(pane)
        delay = self.schedule.delay()
        if consent is None or delay is None:
            self._reset()
            return
        if delay > .001:
            self._arm()
            return
        if self._inflight is not None or self._blocked(pane):
            self._arm(1)
            return

        token = object()
        permit = Event()
        permit.set()
        outcome = None
        def completed(result):
            nonlocal outcome
            outcome = result
        def finished():
            if self._inflight is not token:
                return
            self._inflight = None
            self._permit = None
            self._finished(pane, consent, outcome or AutoFetchResult(outcome=AutoFetchOutcome.ERROR))

        if not pane.controller.request_auto_fetch(consent, allow_transport=permit.is_set,
                                                  on_result=completed, on_finished=finished):
            self._arm(1)
            return
        self._inflight = token
        self._permit = permit
        pane.workspace_page.top_bar.set_busy(True)
        pane.workspace_page.top_bar.show_remote_progress("Автоматический Fetch…", short_text="Авто-Fetch",
                                                        phrases=("Получаем обновления","Ждём ответ Git"))

    def _finished(self, pane, consent, result):
        if self.closed:
            return
        if pane in self.host.panes:
            pane.workspace_page.top_bar.set_busy(False)
        still_current = self._record(pane) == consent and consent.matches(pane.controller.location) if pane in self.host.panes else False
        if result.attempted:
            # Ref changes are shared by all linked worktrees. Never update an
            # old explicit lease expectation; drop its preview conservatively.
            for owner in self.host.panes:
                loc = owner.controller.location
                if loc is not None and loc.common_dir.key == consent.location.common_dir.key:
                    owner.invalidate_auto_fetch_lease()
                    self._refresh_pending.add(owner)
        if pane in self.host.panes and (not still_current or result.outcome is AutoFetchOutcome.DEFERRED):
            pane.workspace_page.top_bar.clear_remote_status()
        if still_current:
            if result.outcome is AutoFetchOutcome.SUCCESS:
                self._status(pane, "Авто-Fetch завершён.", transient=True)
            elif result.outcome is not AutoFetchOutcome.DEFERRED:
                self._pause(pane, consent, result.outcome)
        if pane is self.pane:
            if (still_current and result.outcome is AutoFetchOutcome.DEFERRED and self.visible):
                self._arm(1)
            else:
                self._reset()
        else:
            self._arm()
        self._arm_refresh()

    def _arm_refresh(self, delay=1):
        if self.visible and not self.closed and self.pane in self._refresh_pending:
            self.refresh_timer.start(delay)

    def _refresh_after_fetch(self):
        pane = self.pane
        if not self.visible or self.closed or pane not in self._refresh_pending:
            return
        if self._blocked(pane):
            self._arm_refresh(1000)
            return
        target, shown = pane._open_worktree_diff, pane._last_worktree_diff
        accepted = False
        def accept():
            nonlocal accepted
            accepted = (not self.closed and self.visible and pane is self.pane
                        and pane._open_worktree_diff == target and pane._last_worktree_diff is shown)
            return accepted
        def finished():
            if accepted:
                self._refresh_pending.discard(pane)
            self._arm_refresh(250)
        if not pane.controller.request_local_refresh(target, accept, finished,
                                                     journal_source=GitCommandSource.BACKGROUND):
            self._arm_refresh(250)
