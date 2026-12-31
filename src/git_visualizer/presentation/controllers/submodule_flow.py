"""Parent/child reservation and session-bound confirmation for direct gitlinks."""
from git_visualizer.localization import tr
from dataclasses import replace
from functools import partial
from os.path import normcase

from git_visualizer.domain.models.submodule import SubmoduleCheckoutPlan, SubmoduleDetail, SubmoduleState
from git_visualizer.presentation.controllers.worktree_flow import _WorktreePermit
from git_visualizer.presentation.controllers.list_read import submit_dialog_read
from git_visualizer.presentation.workers.task_runner import ResourceKey


class SubmoduleFlow:
    def _init_submodules(self):
        self._submodule_view = self._submodule_request = 0
        self._submodule_snapshot = self._submodule_detail = self._submodule_permit = None
        self._submodule_list_wait = None

    @property
    def submodule_list_waiting(self):
        return self._submodule_list_wait is not None

    @property
    def submodule_busy(self):
        return self._confirmed_write_name == "submodule-checkout"

    def new_submodule_view(self):
        if self.repository is None or self.location is None or self.submodule_busy:
            return None
        self.cancel_submodule_view()
        return self._submodule_view

    def cancel_submodule_view(self, view=None):
        if view is not None and view != self._submodule_view:
            return
        if self._submodule_list_wait is not None:
            self._submodule_list_wait.cancel()
        if self._submodule_permit is not None:
            self._submodule_permit.clear()
        self._submodule_view += 1
        self._submodule_request += 1
        self._submodule_snapshot = self._submodule_detail = None

    def _submodule_read(self, view, works, callback, *, name, wait_slot=None):
        if (self.repository is None or self.location is None or view != self._submodule_view
                or self.submodule_busy):
            return False
        session, location = self._session, self.location
        self._submodule_request += 1
        request = self._submodule_request
        self._submodule_detail = None
        key = self._write_key(self.repository)
        if isinstance(key, ResourceKey):
            key = ResourceKey(resources=key.resources, writing=False,
                              validate=partial(self._repository_service.verify_directories, location))
        def current():
            return (self._session == session and self.location == location and view == self._submodule_view
                    and request == self._submodule_request)

        def deliver(value, error=None):
            if current():
                callback(value, error)
        return submit_dialog_read(self, works, key, name, current, deliver, wait_slot=wait_slot)

    def load_submodules(self, view, callback):
        self._submodule_snapshot = None

        def ready(value, error):
            self._submodule_snapshot = value
            callback(value, error)
        return self._submodule_read(view,
            partial(self._repository_service.list_gitlinks, self.location), ready, name="submodule-list", wait_slot="_submodule_list_wait")

    def inspect_submodule(self, view, snapshot, entry, callback):
        if snapshot is not self._submodule_snapshot:
            return False

        def ready(value, error):
            self._submodule_detail = value
            callback(value, error)
        return self._submodule_read(view,
            partial(self._repository_service.inspect_submodule, self.location, snapshot, entry=entry),
            ready, name="submodule-inspect")

    def verify_submodule_open(self, view, snapshot, detail, callback):
        if snapshot is not self._submodule_snapshot or detail is not self._submodule_detail:
            return False
        def ready(value, error):
            self._submodule_detail = detail if value is not None and error is None else None
            callback(value, error)
        return self._submodule_read(view,
            partial(self._repository_service.verify_submodule_open, self.location, snapshot,
                    entry=detail.entry, expected_child=detail.location),
            ready, name="submodule-open-proof")

    def _project_confirmed_gitlink(self, snapshot, plan):
        """Refresh only the verified gitlink in the existing Changes sample.

        Never run a recursive parent status, and never advertise the other
        cached entries as newly read. Invalidate the old foreground proof.
        """
        displayed = self._displayed_snapshot
        if (displayed is None or displayed.state is not None or displayed.manual_evidence is None
                or displayed.manual_evidence.index != snapshot.index_digest
                or self.repository.head_commit != snapshot.parent_head):
            return False
        adjusted = []
        for item in displayed.changes:
            if item.path != plan.entry.path:
                adjusted.append(item)
                continue
            if item.is_conflicted or item.is_untracked:
                return False
            if item.staged_change is not None:
                adjusted.append(replace(item, unstaged_change=None))
        # If HEAD/index differ but the old sample had no staged row, it is
        # incomplete; the precise module dialog remains the authoritative view.
        if plan.entry.head_oid != plan.entry.index_oid and not any(
                item.path == plan.entry.path and item.is_staged for item in adjusted):
            return False
        self._displayed_snapshot = replace(displayed, changes=tuple(adjusted), manual_evidence=None)
        self._changes = tuple(adjusted)
        self.local_refresh_applying = True
        try:
            self.changes_loaded.emit(self._changes)
        finally:
            self.local_refresh_applying = False
        return True

    def perform_submodule(self, view, plan, callback):
        if (self.repository is None or self.location is None or self.operation_state is not None
                or self.confirmed_write_busy or self.recovery_busy or self.rebase_write_busy
                or view != self._submodule_view or self._submodule_detail is None
                or plan is not self._submodule_detail.plan or not isinstance(plan, SubmoduleCheckoutPlan)):
            return False
        # The tabbed host gives one application-wide TaskRunner. Never launch
        # using a legacy per-tab string key without both physical reservations.
        key = self._write_key(self.repository)
        if not isinstance(key, ResourceKey):
            return False
        child = plan.child
        resources = (*key.resources, f"worktree:{child.worktree.key}",
                     f"git-common:{child.common_dir.key}", f"destination:{normcase(str(child.worktree.path))}")
        location, session = self.location, self._session
        permit = _WorktreePermit()

        def validate():
            self._repository_service.verify_directories(location)
            self._repository_service.verify_directories(child)
        key = ResourceKey(resources=tuple(dict.fromkeys(resources)), validate=validate)

        def work():
            # No nested submit: keep the union for writer and postcondition.
            return self._repository_service.checkout_pinned_submodule(location, plan, pre_write_check=permit.claim)

        task = self._runner.submit(work, key=key, name="submodule-checkout")
        if task is None:
            return False
        self._submodule_permit = permit
        self._confirmed_write_name = "submodule-checkout"
        self._submodule_snapshot = self._submodule_detail = None

        def done(snapshot, error=None):
            self._submodule_permit = None
            self._confirmed_write_name = None
            current = (session == self._session and location == self.location
                       and view == self._submodule_view)
            detail = None
            projected = False
            if snapshot is not None and session == self._session and location == self.location:
                projected = self._project_confirmed_gitlink(snapshot, plan)
            if current and snapshot is not None:
                self._submodule_snapshot = snapshot
                detail = SubmoduleDetail(entry=plan.entry, state=SubmoduleState.MATCH,
                    location=child, oid=plan.target_oid, branch=plan.branch if plan.old_oid == plan.target_oid else None,
                    reason=tr('Локальный результат подтверждён. Повторный checkout не требуется.'))
                self._submodule_detail = detail
            callback(snapshot if current else None, detail, error, current, child, projected)
        task.succeeded.connect(done)
        task.failed.connect(lambda failure: done(None, failure.exception))
        return True
