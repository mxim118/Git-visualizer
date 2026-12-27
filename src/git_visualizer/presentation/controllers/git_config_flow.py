"""Owner-bound common-local Git Config; one reservation, late proof and permit."""
from functools import partial

from git_visualizer.domain.models.git_config import ConfigApplyResult, ConfigPlan
from git_visualizer.presentation.controllers.worktree_flow import _WorktreePermit
from git_visualizer.presentation.workers.task_runner import ResourceKey


class GitConfigFlow:
    def _init_git_config(self):
        self._config_view = self._config_request = 0
        self._config_snapshot = self._config_permit = None

    @property
    def git_config_busy(self):
        return self._confirmed_write_name == "git-config-write"

    def new_git_config_view(self):
        if self.repository is None or self.location is None or self.git_config_busy:
            return None
        self.cancel_git_config_view()
        return self._config_view

    def cancel_git_config_view(self, view=None):
        if view is not None and view != self._config_view:
            return
        if self._config_permit is not None:
            self._config_permit.clear()
        self._config_view += 1
        self._config_request += 1
        self._config_snapshot = None

    def load_git_config(self, view, callback):
        if (self.repository is None or self.location is None or view != self._config_view
                or self.git_config_busy):
            return False
        session, location = self._session, self.location
        self._config_request += 1
        number = self._config_request
        self._config_snapshot = None
        key = self._write_key(self.repository)
        if isinstance(key, ResourceKey):
            key = ResourceKey(resources=key.resources, writing=False,
                              validate=partial(self._repository_service.verify_directories, location))
        task = self._runner.submit(partial(self._repository_service.read_allowed_config, location),
                                   key=key, name="git-config-read")
        if task is None:
            return False

        def deliver(value, error=None):
            if (self._session == session and self.location == location and view == self._config_view
                    and number == self._config_request):
                self._config_snapshot = value
                callback(value, error)
        task.succeeded.connect(deliver)
        task.failed.connect(lambda f: deliver(None, f.exception))
        return True

    def apply_git_config(self, view, plan, callback):
        if (self.repository is None or self.location is None or self.operation_state is not None
                or self.confirmed_write_busy or self.recovery_busy or self.rebase_write_busy
                or view != self._config_view or not isinstance(plan, ConfigPlan)
                or plan.snapshot is not self._config_snapshot):
            return False
        location, session = self.location, self._session
        key = self._write_key(self.repository)
        if not isinstance(key, ResourceKey):
            return False
        permit = _WorktreePermit()
        task = self._runner.submit(partial(self._repository_service.apply_local_config,
                                           location, plan, pre_write_check=permit.claim),
                                   key=key, name="git-config-write")
        if task is None:
            return False
        self._config_permit = permit
        self._confirmed_write_name = "git-config-write"
        self._config_snapshot = None
        def done(result, error=None):
            self._config_permit = None
            self._confirmed_write_name = None
            current = (session == self._session and location == self.location
                       and view == self._config_view)
            if current and isinstance(result, ConfigApplyResult):
                self._config_snapshot = result.snapshot
            callback(result, error, current, location)
        task.succeeded.connect(done)
        task.failed.connect(lambda f: done(None, f.exception))
        return True
