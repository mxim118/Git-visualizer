"""Bounded admission of fresh read-only Worktrees/Submodules lists.

The existing common-dir/worktree reservation remains authoritative. Never
queue a writer or a network action, reuse a sampled list, or bypass a worker
guard. Only an already-running, known local reader may release before the
new view's one fresh list request.
"""
from git_visualizer.localization import tr
from time import monotonic

from PySide6.QtCore import QTimer

from git_visualizer.application.errors import ManualActionCancelled
from git_visualizer.presentation.workers.task_runner import ResourceKey


# Same bounded user wait as the foreground local-refresh gate. This is only
# an admission wait, independent of the normal list worker's own deadline.
LIST_WAIT_MS = 12000
_WAITABLE = frozenset({"local-refresh", "worktree-list", "submodule-list"})


class _PendingListRead:
    def __init__(self, controller, slot, key, blockers, current, submit, deliver):
        self.controller, self.slot, self.key = controller, slot, key
        self.blockers, self.current = blockers, current
        self.submit, self.deliver = submit, deliver
        self.deadline = monotonic() + LIST_WAIT_MS / 1000
        self.live = True
        self.timer = QTimer(controller)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._expire)
        for task in blockers:
            task.finished.connect(self._resume)
        self.timer.start(LIST_WAIT_MS)

    def cancel(self):
        if not self.live:
            return
        self.live = False
        self.timer.stop()
        self.timer.deleteLater()
        for task in self.blockers:
            task.finished.disconnect(self._resume)
        self.blockers = frozenset()
        if getattr(self.controller, self.slot) is self:
            setattr(self.controller, self.slot, None)

    def _expire(self):
        self._stop_with_error(tr('Локальное чтение не завершилось за 12 секунд. Повторите обновление списка.'))

    def _stop_with_error(self, message):
        if not self.live:
            return
        self.cancel()
        if self.current():
            self.deliver(None, ManualActionCancelled(message))

    def _resume(self):
        if not self.live:
            return
        if not self.current():
            self.cancel()
            return
        if monotonic() >= self.deadline:
            self._expire()
            return
        scope = self.controller.task_scope
        if scope is None:
            self.cancel()
            return
        # The runner has released the finished reader's reservation before
        # emitting its external finished callbacks. A competing operation may
        # have acquired it in the meantime; don't queue behind that operation.
        blockers = frozenset(scope.blocking_tasks(self.key))
        if blockers and blockers <= self.blockers:
            return
        self.cancel()
        if blockers or self.controller.write_in_progress or not self.submit():
            self.deliver(None, ManualActionCancelled(
                tr('Репозиторий заняла другая операция Git. Повторите обновление списка.')))


def submit_dialog_read(controller, work, key, name, current, deliver, *, wait_slot=None):
    """Submit normally; for a fresh list only, wait on existing local readers."""
    def submit():
        if not current():
            return False
        task = controller._runner.submit(work, key=key, name=name)
        if task is None:
            return False
        task.succeeded.connect(deliver)
        task.failed.connect(lambda failure: deliver(None, failure.exception))
        return True

    if submit():
        return True
    scope = controller.task_scope
    if (wait_slot is None or scope is None or not isinstance(key, ResourceKey)
            or not current() or controller.write_in_progress):
        return False
    blockers = frozenset(scope.blocking_tasks(key))
    if not blockers or any(task.writing or task.name not in _WAITABLE for task in blockers):
        return False
    pending = getattr(controller, wait_slot)
    if pending is not None:
        pending.cancel()
    setattr(controller, wait_slot,
            _PendingListRead(controller, wait_slot, key, blockers, current, submit, deliver))
    return True
