"""Owner/session bound worktree reads and exactly one confirmed shared writer."""
from git_visualizer.localization import tr
from functools import partial
from os.path import normcase
from threading import Lock

from git_visualizer.application.errors import ManualActionCancelled
from git_visualizer.domain.models.worktree import WorktreeAddPlan, WorktreeRemovePlan
from git_visualizer.presentation.workers.task_runner import ResourceKey
from git_visualizer.presentation.controllers.list_read import submit_dialog_read


class _WorktreePermit:
    """Cleared in the GUI thread on focus/view invalidation; claimed by a worker once."""
    def __init__(self):
        self._lock = Lock()
        self._live = True

    def clear(self):
        with self._lock:
            self._live = False

    def claim(self):
        with self._lock:
            if not self._live:
                raise ManualActionCancelled(tr('Вкладка или подтверждение изменились. Запись не начата.'))
            self._live = False


class WorktreeFlow:
    def _init_worktrees(self):
        self._worktree_view = 0
        self._worktree_request = 0
        self._worktree_snapshot = None
        self._worktree_plan = None
        self._worktree_permit = None
        self._worktree_list_wait = None

    @property
    def worktree_list_waiting(self):
        return self._worktree_list_wait is not None

    @property
    def worktree_busy(self):
        return self._confirmed_write_name == "worktree-write"

    def new_worktree_view(self):
        if self.repository is None or self.location is None or self.worktree_busy:
            return None
        self.cancel_worktree_view()
        return self._worktree_view

    def cancel_worktree_view(self, view=None):
        if view is not None and view != self._worktree_view:
            return
        if self._worktree_list_wait is not None:
            self._worktree_list_wait.cancel()
        if self._worktree_permit is not None:
            self._worktree_permit.clear()
        self._worktree_view += 1
        self._worktree_request += 1
        self._worktree_snapshot = self._worktree_plan = None

    def _worktree_read_key(self):
        key = self._write_key(self.repository)
        if isinstance(key, ResourceKey):
            return ResourceKey(resources=key.resources, writing=False,
                               validate=partial(self._repository_service.verify_directories, self.location))
        return key

    def _request_worktree(self, view, work, result_handler, *, name, wait_slot=None):
        if (self.repository is None or self.location is None or view != self._worktree_view
                or self.worktree_busy):
            return False
        session, location = self._session, self.location
        self._worktree_request += 1
        request = self._worktree_request
        self._worktree_plan = None
        key = self._worktree_read_key()

        def current():
            return (self._session == session and self.location == location and view == self._worktree_view
                    and request == self._worktree_request)

        def deliver(value, error=None):
            if current():
                result_handler(value, error)
        return submit_dialog_read(self, work, key, name, current, deliver, wait_slot=wait_slot)

    def load_worktrees(self, view, callback):
        self._worktree_snapshot = None

        def ready(value, error):
            self._worktree_snapshot = value
            callback(value, error)
        return self._request_worktree(view,
            partial(self._repository_service.list_worktrees, self.location),
            ready, name="worktree-list", wait_slot="_worktree_list_wait")

    def prepare_worktree(self, view, snapshot, callback, *, target=None, branch=None,
                         oid=None, entry=None):
        if snapshot is not self._worktree_snapshot:
            return False
        if entry is None:
            work = partial(self._repository_service.prepare_worktree_add, self.location, snapshot,
                           target=target, branch=branch, oid=oid)
        else:
            work = partial(self._repository_service.prepare_worktree_remove, self.location,
                           snapshot, entry=entry)

        def ready(value, error):
            self._worktree_plan = value
            callback(value, error)
        return self._request_worktree(view, work, ready, name="worktree-preview")

    def perform_worktree(self, view, plan, callback):
        if (self.repository is None or self.location is None or self.operation_state is not None
                or self.confirmed_write_busy or self.recovery_busy or self.rebase_write_busy
                or view != self._worktree_view or plan is not self._worktree_plan
                or not isinstance(plan, (WorktreeAddPlan, WorktreeRemovePlan))):
            return False
        session, location = self._session, self.location
        permit = _WorktreePermit()
        key = self._write_key(self.repository)
        if isinstance(key, ResourceKey):
            target = plan.target if isinstance(plan, WorktreeAddPlan) else plan.entry.path
            resources = [*key.resources, f"destination:{normcase(str(target))}"]
            if isinstance(plan, WorktreeRemovePlan):
                resources.append(f"worktree:{plan.entry.location.worktree.key}")
            else:
                resources.append(f"destination-parent:{plan.parent.key}")
            key = ResourceKey(resources=tuple(dict.fromkeys(resources)), validate=key.validate)

        def work():
            try:
                return self._repository_service.apply_worktree(
                    location, plan, pre_write_check=permit.claim), None
            except Exception as error:
                # Any native failure may have changed the registry. Never retry
                # or clean up an incomplete path, reconcile under the same lock.
                try:
                    snapshot = self._repository_service.list_worktrees(location)
                except Exception:
                    snapshot = None
                return snapshot, error

        task = self._runner.submit(work, key=key, name="worktree-write")
        if task is None:
            return False
        self._worktree_permit = permit
        self._confirmed_write_name = "worktree-write"
        self._worktree_plan = None
        self._worktree_snapshot = None
        def done(result):
            self._worktree_permit = None
            self._confirmed_write_name = None
            snapshot, error = result
            current = (session == self._session and location == self.location
                       and view == self._worktree_view)
            if current:
                self._worktree_snapshot = snapshot
            # The UI must report a finished native operation even when its
            # preview was retired; it cannot reapply an old result to a new view.
            callback(snapshot if current else None, error, current)
        task.succeeded.connect(done)
        task.failed.connect(lambda failure: done((None, failure.exception)))
        return True
